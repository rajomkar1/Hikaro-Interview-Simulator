"""Practice features around sessions (server side):

  POST /practice/mock/turn            mock interview: feedback + a better answer + the next question
  GET  /practice/questions            question bank: every question asked across sessions (+ mock questions)
  POST /practice/tailor               resume tailored to the job + "gaps to prepare for"
  GET  /practice/session/{code}/export  and  GET /trainer/api/logs/{code}/export   (?format=md|html)
  POST /practice/session/{code}/notes   AI notes (also generated automatically when a log is uploaded)

AI notes are a plain summary for the trainer and student: topics covered, where help was needed, what to
practise next. No scores, no ranking.
"""
import html, json, os, re, threading
from datetime import datetime
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field
from listener_server import claude
from trainer import storage

router = APIRouter()
NOTES_MODEL = os.getenv('NOTES_MODEL', 'claude-sonnet-5-5')
MOCK_MODEL = os.getenv('MOCK_MODEL', 'claude-sonnet-5-5')
TAILOR_MODEL = os.getenv('TAILOR_MODEL', 'claude-sonnet-5-5')


def _key():
    key = os.getenv('ANTHROPIC_API_KEY', '')
    if not claude.provider_key_configured(key):
        raise HTTPException(503, ('GROQ_API_KEY' if claude.provider() == 'groq' else 'ANTHROPIC_API_KEY') + ' is not configured on the server')
    return key


def _self_service(request):
    from trainer.router import _self_service as check
    check(request)


def _norm(text):
    return ' '.join(re.findall(r'[a-z0-9]+', (text or '').lower()))


# ---------------- session timeline (used by notes, export and the question bank) ----------------
def timeline(events):
    """Questions with their suggested answers, what the student said, and the help given."""
    items = []; current = None; transcript = []; start_wall = None; last_t = 0
    button_text = {}; button_help = {}   # quick-button results (pre-loads count only once the student opens them)
    for ev in events:
        etype = ev.get('type'); t = ev.get('t', 0); last_t = max(last_t, t or 0)
        if etype == 'session_start': start_wall = ev.get('wall')
        if etype == 'listener_event':
            kind = ev.get('event'); speech = (ev.get('classification') or {}).get('speech_type')
            if kind == 'question_committed' and speech in ('new_question', 'follow_up', 'sub_question') and ev.get('text'):
                if current and _norm(current['question']) == _norm(ev['text']): continue
                current = {'question': ev['text'], 'kind': speech, 't': t, 'answer': '', 'source': '', 'student': [], 'help': []}
                items.append(current); transcript.append((t, 'Interviewer', ev['text']))
            elif kind in ('interviewer_statement', 'interviewer_small_talk', 'interviewer_instruction') and ev.get('text'):
                transcript.append((t, 'Interviewer', ev['text']))
            elif kind == 'candidate_turn' and ev.get('text'):
                transcript.append((t, 'Student', ev['text']))
                if current: current['student'].append(ev['text'])
            elif kind in ('candidate_stuck', 'candidate_not_started') and current:
                current['help'].append({'kind': 'stuck' if kind == 'candidate_stuck' else 'not started'})
        elif etype == 'answer_completed' and current and ev.get('answer'):
            current['answer'] = ev['answer']; current['source'] = 'live'
        elif etype == 'answer_chat_completed' and current and ev.get('answer'):
            current['help'].append({'kind': 'chat', 'text': ev.get('instruction', ''), 'answer': ev['answer']})
        elif etype == 'answer_action_completed' and current is not None:
            key = (id(current), ev.get('action')); button_text[key] = ev.get('answer', '')
            if key in button_help: button_help[key]['answer'] = button_text[key]
        elif etype == 'answer_action' and current is not None:
            key = (id(current), ev.get('action'))
            if key not in button_help:
                button_help[key] = {'kind': 'button', 'text': ev.get('label', ev.get('action', '')), 'answer': button_text.get(key, '')}
                current['help'].append(button_help[key])
        elif etype == 'ready_answer_hit' and current:
            current['source'] = ev.get('source', 'prepared')
        elif etype == 'coach_result' and current is not None:
            r = ev.get('result') or {}
            current['help'].append({'kind': ev.get('coach_type'), 'text': r.get('text', ''), 'code': r.get('code', ''),
                                    'tests': (r.get('test_result') or {}).get('message', ''), 'complexity': r.get('complexity', '')})
        elif etype == 'mock_turn':
            current = {'question': ev.get('question', ''), 'kind': 'mock', 't': t, 'answer': ev.get('better_answer', ''), 'source': 'mock',
                       'student': [ev.get('answer', '')] if ev.get('answer') else [], 'help': [{'kind': 'feedback', 'text': ev.get('feedback', '')}]}
            items.append(current); transcript.append((t, 'Interviewer', current['question']))
            if ev.get('answer'): transcript.append((t, 'Student', ev['answer']))
    return {'items': items, 'transcript': transcript, 'start': start_wall, 'duration_s': int(last_t / 1000)}


def digest(tl, limit=14000):
    lines = []
    for i, q in enumerate(tl['items'], 1):
        lines.append(f"Q{i} ({q['kind']}): {q['question']}")
        if q['answer']: lines.append('  suggested answer: ' + q['answer'][:300].replace('\n', ' / '))
        if q['student']: lines.append('  student said: ' + ' '.join(q['student'])[:500])
        for h in q['help']:
            lines.append(f"  help ({h['kind']}): " + (h.get('text') or '')[:200] + (f" [tests: {h['tests']}]" if h.get('tests') else ''))
    return '\n'.join(lines)[:limit]


NOTES_SYSTEM = """You write short notes after an interview PRACTICE session for the student and the trainer. No scores, no ratings, no ranking. Use plain simple English. Format (Markdown):
## Topics covered
(3-8 bullets)
## Where help was needed
(bullets: questions where the student got stuck, needed hints, or did not start; say what was missing)
## Practise next
(3-5 concrete bullets: topics or questions to practise, explained simply)
Base everything only on the session digest; do not invent events."""


def generate_notes(code):
    events = storage.read_log_events(code)
    tl = timeline(events)
    if not tl['items']: notes = '## Topics covered\n- No interview questions were recorded in this session.'
    else:
        msg = claude.complete(_key(), NOTES_MODEL, NOTES_SYSTEM, [{'role': 'user', 'content': 'SESSION DIGEST:\n' + digest(tl)}],
                              max_tokens=3000, effort='low', timeout=90)
        notes = claude.text_of(msg)
    storage.save_notes(code, notes)
    return notes


def generate_notes_in_background(code):
    def run():
        try: generate_notes(code)
        except Exception as exc: storage.save_notes(code, f'(AI notes could not be generated: {str(exc)[:200]})')
    threading.Thread(target=run, daemon=True, name='SessionNotes').start()


@router.post('/practice/session/{code}/notes')
def session_notes(code: str, request: Request):
    _self_service(request)
    if not storage.get_session(code): raise HTTPException(404, 'Unknown session.')
    return {'notes': generate_notes(code)}


# ---------------- export ----------------
def _fmt(seconds):
    return f'{seconds // 60:02d}:{seconds % 60:02d}'


def export_markdown(code):
    row = storage.get_session(code)
    if not row: raise HTTPException(404, 'Unknown session.')
    tl = timeline(storage.read_log_events(code)); notes = storage.load_notes(code)
    out = [f"# Practice session {code}", '',
           f"- Student: {row.get('candidate_name') or '-'}", f"- Role: {row.get('role') or '-'}",
           f"- Date: {(tl['start'] or row.get('created_at') or '')[:16].replace('T', ' ')}", f"- Duration: {_fmt(tl['duration_s'])}",
           f"- Questions: {len(tl['items'])}", '']
    if notes: out += ['## AI notes', '', notes, '']
    out += ['## Questions and answers', '']
    for i, q in enumerate(tl['items'], 1):
        out += [f"### Q{i}. {q['question']}", f"*{q['kind'].replace('_', ' ')} · at {_fmt(q['t'] // 1000)}*", '']
        if q['answer']: out += [f"**Suggested answer** ({q['source'] or 'live'}):", ''] + [f'> {line}' for line in q['answer'].splitlines() if line.strip()] + ['']
        if q['student']: out += ['**Student said:** ' + ' '.join(q['student']), '']
        for h in q['help']:
            label = {'feedback': 'Feedback', 'chat': 'Chat', 'stuck': 'Got stuck', 'not started': 'Did not start', 'button': 'Quick button'}.get(h['kind'], f"Help ({h['kind']})")
            out.append(f"**{label}:** " + (h.get('text') or ''))
            if h.get('answer') and h['kind'] in ('button', 'chat'): out += [''] + [f'> {line}' for line in h['answer'].splitlines() if line.strip()]
            if h.get('code'): out += ['', '```', h['code'], '```']
            if h.get('tests'): out.append(f"Tests: {h['tests']}")
            if h.get('complexity'): out.append(f"Complexity: {h['complexity']}")
            out.append('')
    out += ['## Transcript', ''] + [f"`{_fmt(t // 1000)}` **{who}:** {text}" for t, who, text in tl['transcript']]
    return '\n'.join(out) + '\n'


def markdown_to_html(md, title):
    """Small converter for our own export format (headings, quotes, code blocks, bold, bullets)."""
    body = []; in_code = False
    for line in md.splitlines():
        if line.startswith('```'):
            body.append('</pre>' if in_code else '<pre>'); in_code = not in_code; continue
        if in_code: body.append(html.escape(line)); continue
        esc = html.escape(line)
        esc = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', esc); esc = re.sub(r'`(.+?)`', r'<code>\1</code>', esc); esc = re.sub(r'(?<!\*)\*([^*]+)\*(?!\*)', r'<i>\1</i>', esc)
        if line.startswith('### '): body.append(f'<h3>{esc[4:]}</h3>')
        elif line.startswith('## '): body.append(f'<h2>{esc[3:]}</h2>')
        elif line.startswith('# '): body.append(f'<h1>{esc[2:]}</h1>')
        elif line.startswith('> '): body.append(f'<blockquote>{esc[5:]}</blockquote>')
        elif line.startswith('- '): body.append(f'<li>{esc[2:]}</li>')
        elif line.strip(): body.append(f'<p>{esc}</p>')
    style = ('body{font-family:Segoe UI,Arial,sans-serif;max-width:860px;margin:24px auto;color:#172033;line-height:1.5;padding:0 16px}'
             'h1{font-size:24px}h2{font-size:19px;border-bottom:1px solid #ddd;padding-bottom:4px;margin-top:28px}h3{font-size:15px;margin-top:20px}'
             'blockquote{margin:2px 0;padding:2px 10px;border-left:3px solid #2563eb;background:#f3f6fb}'
             'pre{background:#0f172a;color:#e2e8f0;padding:10px;border-radius:6px;white-space:pre-wrap;font-size:12px}code{background:#eef2f7;padding:0 3px}'
             '.bar{position:sticky;top:0;background:white;padding:8px 0}@media print{.bar{display:none}}')
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title><style>{style}</style></head><body>'
            '<div class="bar"><button onclick="window.print()">Save as PDF / Print</button></div>' + '\n'.join(body) + '</body></html>')


def _export(code, fmt):
    md = export_markdown(code)
    if fmt == 'html': return HTMLResponse(markdown_to_html(md, f'Practice session {code}'))
    return PlainTextResponse(md, media_type='text/markdown', headers={'Content-Disposition': f'attachment; filename="practice_{code}.md"'})


@router.get('/practice/session/{code}/export')
def practice_export(code: str, request: Request, format: str = 'md'):
    _self_service(request); return _export(code, format)


@router.get('/trainer/api/logs/{code}/export')
def trainer_export(code: str, request: Request, format: str = 'md'):
    from trainer.router import _admin
    _admin(request); return _export(code, format)


# ---------------- question bank ----------------
@router.get('/practice/questions')
def question_bank(request: Request):
    _self_service(request)
    bank = {}
    for code in storage.sessions_with_logs():
        row = storage.get_session(code) or {}
        try: tl = timeline(storage.read_log_events(code))
        except Exception: continue
        for q in tl['items']:
            key = _norm(q['question'])
            if len(key.split()) < 3: continue
            item = bank.setdefault(key, {'question': q['question'], 'answer': '', 'times_asked': 0, 'last_asked': '', 'kind': q['kind']})
            item['times_asked'] += 1; item['last_asked'] = max(item['last_asked'], (row.get('created_at') or '')[:10])
            if q['answer']: item['answer'] = q['answer']
    return {'questions': sorted(bank.values(), key=lambda x: (x['last_asked'], x['times_asked']), reverse=True)}


# ---------------- mock interview ----------------
MOCK_SYSTEM = """You are a friendly but rigorous job interviewer running a realistic mock interview for PRACTICE, speaking out loud.
Use the candidate profile (role, resume, projects, job description, experience_level). Mix behavioural, role-specific and technical questions appropriate to the role and the candidate's level; one question at a time, under 40 words, because it is spoken.
For the candidate's previous answer give: feedback - one or two kind, specific sentences (what was good, what was missing); better_answer - a short model answer the candidate could say (3-5 spoken lines, first line a direct one-sentence answer, grounded only in the profile; for a beginner, use the simplest words and explain any technical term).
Return JSON only."""
MOCK_SCHEMA = {'type': 'object', 'additionalProperties': False, 'properties': {
    'feedback': {'type': 'string'}, 'better_answer': {'type': 'string'}, 'next_question': {'type': 'string'}},
    'required': ['feedback', 'better_answer', 'next_question']}


class MockTurn(BaseModel):
    history: list = Field(default_factory=list)     # [{question, answer}] so far, last one just answered
    questions: list = Field(default_factory=list)   # optional fixed list (mock from real questions)
    total: int = 8


@router.post('/practice/mock/turn')
def mock_turn(payload: MockTurn, request: Request):
    _self_service(request)
    asked = len(payload.history); done = asked >= max(1, payload.total)
    fixed_next = payload.questions[asked] if asked < len(payload.questions) else None
    if payload.questions and asked >= len(payload.questions): done = True
    if asked == 0 and fixed_next:
        return {'feedback': '', 'better_answer': '', 'question': fixed_next, 'done': False}
    profile, _ = storage.load_profile()
    flat = dict(profile or {}); flat.update((profile or {}).get('profile') or {})
    last = payload.history[-1] if payload.history else None
    user = {'questions_asked_so_far': [h.get('question') for h in payload.history],
            'previous_question': last.get('question') if last else None, 'candidate_answer': (last or {}).get('answer') or '(no answer given)',
            'instruction': ('Start the interview: greet briefly and ask the first question. feedback and better_answer are empty strings.' if asked == 0 else
                            'Give feedback and a better answer for the previous answer.' +
                            (' The interview is finishing: next_question is an empty string.' if done else
                             (f' The next question is fixed: "{fixed_next}" - copy it into next_question.' if fixed_next else ' Then ask the next question.')))}
    msg = claude.complete(_key(), MOCK_MODEL, MOCK_SYSTEM, [{'role': 'user', 'content': json.dumps(user, ensure_ascii=False)}], max_tokens=3000,
                          effort='low', json_schema=MOCK_SCHEMA, profile=claude.profile_text(flat), fast=True, timeout=60)
    result = claude.json_of(msg)
    question = '' if done else (fixed_next or result.get('next_question', ''))
    return {'feedback': result.get('feedback', ''), 'better_answer': result.get('better_answer', ''), 'question': question, 'done': done or not question}


# ---------------- resume tailoring ----------------
TAILOR_SYSTEM = """You are an expert resume writer. Rewrite the candidate's resume for the target job. Keep every fact true: never invent employers, titles, dates, degrees, numbers or skills that are not in the original. Reorder and rephrase to lead with the most relevant experience and projects, mirror the job's keywords where they truthfully apply, and quantify impact only with numbers already present.
Output clean Markdown: name and contact line, a 2-3 line summary, Skills, Projects, Experience (bullets starting with strong verbs), Education.
Then a line "---" and "## Gaps to prepare for": 3-6 job requirements the resume does not show, each with a one-line, beginner-friendly tip on how to prepare or answer honestly in the interview."""


class TailorPayload(BaseModel):
    job_description: str = ''


@router.post('/practice/tailor')
def tailor(payload: TailorPayload, request: Request):
    _self_service(request)
    profile, _ = storage.load_profile()
    if not profile or not profile.get('resume_text'): raise HTTPException(400, 'Prepare your profile with a resume first.')
    jd = payload.job_description or (profile.get('profile') or {}).get('job_description') or ''
    if not jd.strip(): raise HTTPException(400, 'Add the job description (in Prepare my profile or here).')
    projects = json.dumps(profile.get('repositories') or [], ensure_ascii=False)[:8000]
    msg = claude.complete(_key(), TAILOR_MODEL, TAILOR_SYSTEM, [{'role': 'user', 'content': f'## Target job description\n{jd[:15000]}\n\n## Current resume\n{profile["resume_text"]}\n\n## Project notes from GitHub\n{projects}'}],
                          max_tokens=8000, effort='medium', timeout=180)
    markdown = claude.text_of(msg)
    profile['tailored_resume'] = markdown; storage.save_profile(profile, profile.get('summary', ''))
    return {'markdown': markdown}
