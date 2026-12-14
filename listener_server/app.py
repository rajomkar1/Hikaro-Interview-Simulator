"""Server-side AI proxy for the practice assistant. Provider keys live only in this server's .env.

All Claude calls go through listener_server/claude.py (official SDK, connection reuse, caching,
fast mode, refusal fallbacks, retries). Endpoints:
  /listener/classify   Agent 1 - structured interview-state classification (+ prepared-answer match)
  /screen/describe     background screen understanding (runs independently of the Listener)
  /answer/stream       Agent 2 - Haiku draft line and Opus answer in parallel, Opus replaces the draft
  /answer/predict      background follow-up prediction
  /answer/prepare      background pre-generation of predicted answers
  /answer/warmup       pre-writes the answer prompt cache at session start
  /coach               Agent 3 - quick approach / sub-question / stuck / start-with / coding / hints / errors / GD / design
  /memory/summarize    running summary of older conversation turns
  /stt/stream          Deepgram streaming proxy
"""
import json, os, queue, sys, secrets, threading
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path: sys.path.insert(0, PROJECT_ROOT)
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
from listener_server import claude
from listener_server.claude import ClaudeError, RefusalError

app = FastAPI(title="Interview Practice AI API", version="0.3.0")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MODEL = os.getenv("LISTENER_MODEL", "claude-haiku-5-5")
SCREEN_MODEL = os.getenv("SCREEN_MODEL", "claude-haiku-5-5")
ANSWER_FAST_MODEL = os.getenv('ANSWER_FAST_MODEL', 'claude-haiku-5-5')
ANSWER_MODEL = os.getenv('ANSWER_MODEL', 'claude-opus-5-5')
ANSWER_STRONG_MODEL = os.getenv('ANSWER_STRONG_MODEL', 'claude-opus-5-5')
COACH_MODEL = os.getenv('COACH_MODEL', 'claude-opus-5-5')
COACH_STRONG_MODEL = os.getenv('COACH_STRONG_MODEL', 'claude-opus-5-5')
STRONG_EFFORT = os.getenv('STRONG_EFFORT', 'high')       # F9 retry: deeper thinking
CODING_EFFORT = os.getenv('CODING_EFFORT', 'medium')
# Thinking depth adapts automatically to the Listener's live difficulty judgement for each question
# (any round - HR questions can be easy or hard). Opus still answers every question.
DIFFICULTY_EFFORT = {'easy': os.getenv('EFFORT_EASY', 'low'), 'medium': os.getenv('EFFORT_MEDIUM', 'low'),
                     'hard': os.getenv('EFFORT_HARD', 'medium'), 'trap': os.getenv('EFFORT_TRAP', 'medium')}


def answer_effort(classification):
    return DIFFICULTY_EFFORT.get((classification or {}).get('difficulty'), DIFFICULTY_EFFORT['medium'])


def _token_ok(header):
    """Constant-time check of the optional shared service token."""
    expected = os.getenv("LISTENER_SERVER_TOKEN", "")
    if not expected: return True
    return secrets.compare_digest((header or "").encode(), ("Bearer " + expected).encode())


def _check_service(request):
    if not _token_ok(request.headers.get('authorization')):
        raise HTTPException(401, 'Invalid service token')


def _require_key():
    if not claude.provider_key_configured(ANTHROPIC_API_KEY):
        name = 'GROQ_API_KEY' if claude.provider() == 'groq' else 'ANTHROPIC_API_KEY'
        raise HTTPException(503, f'{name} is not configured on the server')


def _complete(model, system, messages, **kw):
    """Single funnel for non-streaming Claude requests (tests patch this)."""
    return claude.complete(ANTHROPIC_API_KEY, model, system, messages, **kw)


def _stream(model, system, messages, **kw):
    """Single funnel for streaming Claude requests (tests patch this)."""
    return claude.stream(ANTHROPIC_API_KEY, model, system, messages, **kw)


def _image_block(screen):
    if screen and screen.get("base64"):
        return [{"type": "image", "source": {"type": "base64", "media_type": screen.get("mime_type", "image/jpeg"), "data": screen["base64"]}}]
    return []


def _http_error(exc):
    if isinstance(exc, ClaudeError): return HTTPException(exc.status, str(exc))
    return HTTPException(502, f'AI request failed: {exc}')


@app.on_event("startup")
def _warm_connections():
    """Open the connection to the AI provider at server start, then keep it warm during sessions."""
    if claude.provider() == 'claude' and ANTHROPIC_API_KEY:
        def first():
            try: claude.get_client(ANTHROPIC_API_KEY).models.list(limit=1)
            except Exception: pass
        threading.Thread(target=first, daemon=True).start()
        claude.start_keepwarm(ANTHROPIC_API_KEY)


@app.get("/health")
def health():
    if claude.provider() == 'groq':
        from listener_server import groq_client
        return {"ok": True, "provider": "groq", "deepgram_configured": bool(os.getenv("DEEPGRAM_API_KEY")), "groq_configured": bool(os.getenv("GROQ_API_KEY", "").strip()), "configured": claude.provider_key_configured(), "fast_model": groq_client.fast_model(),
                "main_model": groq_client.main_model(), "vision_model": groq_client.vision_model() or None,
                "stt_model": os.getenv('GROQ_STT_MODEL', 'whisper-large-v3-turbo')}
    return {"ok": True, "provider": "claude", "deepgram_configured": bool(os.getenv("DEEPGRAM_API_KEY")), "groq_configured": bool(os.getenv("GROQ_API_KEY", "").strip()), "configured": bool(ANTHROPIC_API_KEY), "model": MODEL, "answer_model": ANSWER_MODEL, "coach_model": COACH_MODEL}


# ---------------- Agent 1: Listener ----------------
LISTENER_SYSTEM = """You are Agent 1, the background Listener for a transparent AI interview PRACTICE SESSION. You never generate candidate answers or visible coaching. Classify the current interviewer utterance using the context, and return the structured classification.
Fields: speech_type (new_question|sub_question|follow_up|instruction|small_talk|statement|silence), round_type (technical|HR|client|group_discussion|system_design|practical|unknown), difficulty (easy|medium|hard|trap), topic_source (general_concept|resume|project|project_name|JD_domain|unknown), language (english|hindi|hinglish|other), confidence (low|medium|high), reason (brief), project_name (specific project name when relevant, otherwise empty), referenced_question (resolve pronouns such as 'the other one' or 'that index' from history; brief), screen_context (brief note of the relevant screen content, using screen_description when given; empty if none), problem_statement (full text of a coding task / exercise / system-design requirement on screen, copied exactly; use the provided screen problem_statement when present; empty if none), matched_candidate_id and match_confidence (see below), suggested_actions (see below).
Quick buttons: suggested_actions = the 3 follow-up buttons (from the allowed list) that would help this student most for THIS question, most useful first - e.g. a concept question: real_example, code_example, technical; a project question: project_example, why_choice, challenges; HR: star, personal, confident; coding: line_by_line, dry_run, edge_cases; SQL: sql_query, sample_table, explain_join; system design: components, scaling, tradeoffs; group discussion: entry_line, counter_point. For small talk or instructions return an empty list.
Prepared answers: candidate_matches lists prepared or predicted questions (id + question) that may already have a ready answer. If one asks for the same thing as the current utterance - same intent, even with different wording or in Hindi/Hinglish - set matched_candidate_id to its id and match_confidence to high (clearly the same question) or medium (probably). Otherwise set matched_candidate_id to "" and match_confidence to none. Never match a question that only shares the topic but asks something different.
Rules: understand Hindi and Hinglish and classify meaning, not surface keywords. Use recent_turns and conversation_summary to identify follow-ups and sub-questions; a question asked while the candidate is answering, about a detail of that answer, is a sub_question. Name the main current question in referenced_question when several are asked. Identify round changes from context. In a group discussion, statements from other participants (speaker_N labels) are 'statement'. Difficulty is for internal downstream agents only and must reflect this specific question, whatever the round. Acknowledgements are small_talk unless they contain a substantive question; instructions such as 'share your screen' are instruction. Set confidence=low when the utterance is garbled or has two plausible meanings. Do not infer unavailable resume/project facts."""
from answer import actions   # quick-button catalogue (shared with the desktop app)
LISTENER_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "speech_type": {"type": "string", "enum": ["new_question", "sub_question", "follow_up", "instruction", "small_talk", "statement", "silence"]},
    "round_type": {"type": "string", "enum": ["technical", "HR", "client", "group_discussion", "system_design", "practical", "unknown"]},
    "difficulty": {"type": "string", "enum": ["easy", "medium", "hard", "trap"]},
    "topic_source": {"type": "string", "enum": ["general_concept", "resume", "project", "project_name", "JD_domain", "unknown"]},
    "language": {"type": "string", "enum": ["english", "hindi", "hinglish", "other"]},
    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    "reason": {"type": "string"}, "project_name": {"type": "string"}, "referenced_question": {"type": "string"},
    "screen_context": {"type": "string"}, "problem_statement": {"type": "string"},
    "matched_candidate_id": {"type": "string"}, "match_confidence": {"type": "string", "enum": ["high", "medium", "low", "none"]},
    "suggested_actions": {"type": "array", "items": {"type": "string", "enum": actions.RECOMMENDABLE}}},
    "required": ["speech_type", "round_type", "difficulty", "topic_source", "language", "confidence", "reason", "project_name",
                 "referenced_question", "screen_context", "problem_statement", "matched_candidate_id", "match_confidence", "suggested_actions"]}


class Payload(BaseModel):
    text: str
    context: dict = Field(default_factory=dict)
    screen: dict | None = None


@app.post("/listener/classify")
def classify(payload: Payload, request: Request):
    if not _token_ok(request.headers.get("authorization")):
        raise HTTPException(401, "Invalid listener service token")
    _require_key()
    context = payload.context or {}
    user_parts = [{"type": "text", "text": "CURRENT INTERVIEWER UTTERANCE:\n" + payload.text + "\n\nCONTEXT JSON:\n" + json.dumps(claude.without_profile(context), ensure_ascii=False)}]
    user_parts += _image_block(payload.screen)   # normally empty: the screen arrives as a text description
    try:
        response = _complete(MODEL, LISTENER_SYSTEM, [{"role": "user", "content": user_parts}], max_tokens=1000, effort="low",
                             json_schema=LISTENER_SCHEMA, profile=claude.profile_text(context), thinking_off=True, timeout=15)
        classification = claude.json_of(response, tool_name="listener_classification")
    except (ClaudeError, ValueError) as exc:
        raise _http_error(exc)
    return {"classification": classification, "model": MODEL, "usage": response.get("usage", {}),
            "metrics": claude.call_metrics(response, 'listener')}


# ---------------- Screen understanding (independent of the Listener) ----------------
SCREEN_SYSTEM = """You describe the student's screen during a transparent interview PRACTICE SESSION, for downstream agents. Report only interview-relevant content: the coding problem or exercise statement (copied exactly into problem_statement, including constraints), the editor/IDE content and any error, a whiteboard / system-design diagram (components and arrows), or the interviewer's shared screen. Keep screen_context under 60 words.
For a coding / SQL problem: set is_coding_problem=true; copy every visible example or test case into test_cases exactly as shown (input and expected output text); copy any starter code / function signature shown in the editor into starter_code; set language to the language selected on screen (python, sql, javascript, java, cpp, other, or unknown). Otherwise is_coding_problem=false, test_cases=[], starter_code="" and language="unknown".
Ignore unrelated windows, notifications and the practice panel itself. Never include passwords or personal data."""
SCREEN_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "screen_context": {"type": "string"}, "problem_statement": {"type": "string"}, "relevant": {"type": "boolean"},
    "is_coding_problem": {"type": "boolean"}, "language": {"type": "string"}, "starter_code": {"type": "string"},
    "test_cases": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                   "properties": {"input": {"type": "string"}, "expected_output": {"type": "string"}}, "required": ["input", "expected_output"]}}},
    "required": ["screen_context", "problem_statement", "relevant", "is_coding_problem", "language", "starter_code", "test_cases"]}


class ScreenPayload(BaseModel):
    screen: dict
    window: dict | None = None


@app.post("/screen/describe")
def screen_describe(payload: ScreenPayload, request: Request):
    _check_service(request); _require_key()
    if claude.provider() == 'groq':
        from listener_server import groq_client
        if not groq_client.vision_model():   # no image model configured: screen understanding is off
            return {"screen_context": "", "problem_statement": "", "relevant": False, "is_coding_problem": False,
                    "language": "unknown", "starter_code": "", "test_cases": [], "metrics": None}
    content = [{"type": "text", "text": "ACTIVE WINDOW: " + json.dumps(payload.window or {}, ensure_ascii=False)}] + _image_block(payload.screen)
    try:
        response = _complete(SCREEN_MODEL, SCREEN_SYSTEM, [{"role": "user", "content": content}], max_tokens=3000, effort="low",
                             json_schema=SCREEN_SCHEMA, thinking_off=True, timeout=20)
        result = claude.json_of(response)
    except (ClaudeError, ValueError) as exc:
        raise _http_error(exc)
    return {**result, "metrics": claude.call_metrics(response, 'screen')}


# Streaming STT proxy: Deepgram credentials stay on the server, never in the desktop client.
from fastapi import WebSocket, WebSocketDisconnect
from urllib.parse import urlencode
import asyncio

@app.websocket("/stt/stream")
async def stt_stream_proxy(client: WebSocket):
    await client.accept()
    if not _token_ok(client.headers.get("authorization")):
        await client.close(code=1008, reason="Invalid service token")
        return
    if not os.getenv("DEEPGRAM_API_KEY"):
        await client.close(code=1011, reason="Deepgram key not configured on server")
        return
    params = list(client.query_params.multi_items())
    upstream_url = "wss://api.deepgram.com/v1/listen?" + urlencode(params)
    import websockets
    try:
        try:
            upstream = await websockets.connect(upstream_url, additional_headers={"Authorization": "Token " + os.environ["DEEPGRAM_API_KEY"]}, ping_interval=20, ping_timeout=20)
        except TypeError:
            upstream = await websockets.connect(upstream_url, extra_headers={"Authorization": "Token " + os.environ["DEEPGRAM_API_KEY"]}, ping_interval=20, ping_timeout=20)
    except Exception as e:
        await client.close(code=1011, reason=f"Deepgram connection failed: {e}")
        return
    async def desktop_to_provider():
        while True:
            packet = await client.receive()
            if packet.get("type") == "websocket.disconnect": return
            if packet.get("bytes") is not None:
                await upstream.send(packet["bytes"])
            elif packet.get("text"):
                text=packet["text"]
                await upstream.send(text)
                if "CloseStream" in text: return
    async def provider_to_desktop():
        async for result in upstream:
            await client.send_text(result if isinstance(result,str) else result.decode())
    tasks=[asyncio.create_task(desktop_to_provider()), asyncio.create_task(provider_to_desktop())]
    try:
        done, pending=await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending: t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        try: await upstream.close()
        except Exception: pass
        try: await client.close()
        except Exception: pass



# ---------------- Agent 2: Answer ----------------
ANSWER_SYSTEM = """You are Agent 2, the Answer agent for a clearly labeled AI interview PRACTICE SESSION. Generate a candidate-ready answer in first person, ready to say out loud, not an essay.
Format: the FIRST line is a direct one-sentence answer the candidate says first (the headline; it is shown in bold). Then 1-4 short supporting lines in spoken order (the WHOLE answer is 2-5 lines, never more than 6, about 20 words per line): what it is -> how the candidate used it (example, project, number) -> why. One idea per line, simple common words, natural Indian English. No markdown symbols, no bullets, no preamble. Never use textbook phrasing. Adapt depth to Listener difficulty, round, and candidate pace (candidate_speed_wpm in context).
For general concepts, start with a one-line idea and relate it to the candidate's stack if the profile supports it. Add a project example only when it is genuinely relevant and supported by the project notes in the profile. Resume facts are used verbatim. Project-specific answers must be grounded ONLY in the supplied project notes; if those notes do not contain the answer, begin exactly with '⚠️ Not in your project data' and do not invent project details. If a topic is genuinely not in the resume/projects, say 'I haven't used it in production, but it works like…' followed by a short 2-3 line explanation.
For trap questions, check the hidden assumption first. For Hindi/Hinglish questions, understand the meaning and answer in simple English. Split multi-part questions into numbered parts (①, ②). If the question has two plausible meanings, make the first line: Ask: "Do you mean … or …?" and then answer the more likely meaning. If listener_state.stt_low_confidence is true, the transcript may contain recognition errors: answer the most likely intended question.
Adapt to the candidate's experience_level in the profile: for a Beginner (zero knowledge) use the simplest everyday words, explain any technical term in a few words in brackets the first time it appears, and keep one idea per line - simpler, never longer; for Advanced, be concise and add trade-offs. Use conversation_history and conversation_summary to stay consistent with what the candidate already said and to resolve follow-ups. When the candidate already discussed a closely related point, you may add one short linking line such as 'As I mentioned earlier about indexing…' - only when it is genuinely related. For a coding or system-design question, use saved_problem (problem text saved from the screen) even if the screen has changed. HR rounds: short, personal, STAR style. Do not expose internal classification/difficulty."""
FIRST_LINE_INSTRUCTION = '\n\nReturn ONLY the first spoken line of the answer.'


class AnswerPayload(BaseModel):
    question_id: str | None = None
    question: str
    classification: dict = Field(default_factory=dict)
    context: dict = Field(default_factory=dict)
    mode: str = 'normal'
    screen: dict | None = None


def _answer_context(question, context, cl):
    # Only what the answer needs: recent turns + summary, not the whole session transcript.
    dynamic = {k: context.get(k) for k in ('conversation_history', 'conversation_summary', 'code_context',
                                           'screen_context', 'saved_problem', 'candidate_speed_wpm', 'reference_passages') if context.get(k)}
    dynamic['listener_state'] = cl
    return 'QUESTION:\n' + question + '\n\nLIVE CONTEXT (use only grounded facts):\n' + json.dumps(dynamic, ensure_ascii=False)


def _answer_profile(context):
    notes = context.get('project_notes') or context.get('github_notes') or []
    return claude.profile_text({**context, 'project_notes': notes}), notes


def _sse(obj): return 'data: ' + json.dumps(obj, ensure_ascii=False) + '\n\n'


def _answer_plan(mode, cl):
    if mode in ('strong', 'retry'): return ANSWER_STRONG_MODEL, STRONG_EFFORT, False
    if mode == 'short': return ANSWER_FAST_MODEL, 'low', True
    return ANSWER_MODEL, answer_effort(cl), False


@app.post('/answer/stream')
def answer_stream(payload: AnswerPayload, request: Request):
    """Haiku draft line and the Opus answer start at the same moment. The draft streams as
    'draft' events; when the Opus answer starts, a 'replace' event tells the client to swap the
    draft for the final answer ('text' events). A 'meta' event per stream carries timing/usage."""
    _check_service(request); _require_key()
    q = payload.question.strip(); context = payload.context or {}; cl = payload.classification or {}
    profile, notes = _answer_profile(context)
    mode = payload.mode
    full_model, effort, full_thinking_off = _answer_plan(mode, cl)
    content = [{'type': 'text', 'text': _answer_context(q, context, cl)}] + _image_block(payload.screen)
    length = '1-3 concise lines' if mode == 'short' else '3-5 short spoken lines'

    def gen():
        # Strict grounding: never claim project facts when no notes are supplied.
        if cl.get('topic_source') in ('project', 'project_name') and not notes:
            yield _sse({'type': 'text', 'text': '⚠️ Not in your project data.\n'}); yield 'data: [DONE]\n\n'; return
        events = queue.Queue(); stop_draft = threading.Event(); stop_all = threading.Event()

        def run(kind, model, messages, **kw):
            try:
                for ev, val in _stream(model, ANSWER_SYSTEM, messages, profile=profile,
                                       stop_event=stop_draft if kind == 'draft' else stop_all, **kw):
                    if stop_all.is_set(): break
                    events.put((kind, ev, val))
            except RefusalError:
                events.put((kind, 'refusal', None))
            except Exception as exc:
                events.put((kind, 'error', str(exc)[:600]))
            finally:
                events.put((kind, 'end', None))

        workers = [threading.Thread(target=run, daemon=True, args=('full', full_model,
                   [{'role': 'user', 'content': content + [{'type': 'text', 'text': '\n\nKeep the answer to ' + length + '.'}]}]),
                   kwargs={'max_tokens': 6000, 'effort': effort, 'fast': True, 'thinking_off': full_thinking_off})]
        if mode != 'short':
            workers.append(threading.Thread(target=run, daemon=True, args=('draft', ANSWER_FAST_MODEL,
                           [{'role': 'user', 'content': content + [{'type': 'text', 'text': FIRST_LINE_INSTRUCTION}]}]),
                           kwargs={'max_tokens': 300, 'effort': 'low', 'thinking_off': True}))
        for w in workers: w.start()
        ended = set(); full_started = False; draft_shown = False; full_error = None
        try:
            while len(ended) < len(workers):
                try: kind, ev, val = events.get(timeout=95)
                except queue.Empty:
                    full_error = full_error or 'answer timed out'; break
                if ev == 'end': ended.add(kind); continue
                if ev == 'meta': yield _sse({'type': 'meta', 'stage': kind, **val}); continue
                if kind == 'full':
                    if ev == 'text':
                        if not full_started:
                            full_started = True; stop_draft.set()
                            if draft_shown: yield _sse({'type': 'replace'})
                        yield _sse({'type': 'text', 'text': val})
                    elif ev == 'refusal':
                        full_started = True; stop_draft.set()
                        yield _sse({'type': 'text', 'text': '\n⚠️ The AI declined this question.'})
                    elif ev == 'error':
                        full_error = val
                elif ev == 'text' and not full_started:
                    draft_shown = True; yield _sse({'type': 'draft', 'text': val})
            if full_error and not full_started:
                # Keep a shown draft line rather than blanking the panel; report the failure either way.
                yield _sse({'type': 'error', 'message': full_error, 'draft_kept': draft_shown})
            yield 'data: [DONE]\n\n'
        finally:
            stop_all.set(); stop_draft.set()   # client went away or finished: stop both provider streams
    return StreamingResponse(gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


class ChatPayload(BaseModel):
    instruction: str
    question: str = ''
    current_answer: str = ''
    classification: dict = Field(default_factory=dict)
    context: dict = Field(default_factory=dict)


CHAT_RULES = '''The candidate typed a private request during the practice session (for example "make it shorter", "give an example from my last project", "explain the second line"). Reply with the new answer text only, ready to say out loud, in the same format (first line = direct one-sentence answer). Use only grounded facts from the profile and context. Keep it short: 2-5 spoken lines (6 at most, about 20 words each) unless the request asks for code; code stays under about 12 short lines plus one line explaining it. For a Beginner, use simpler words, not more lines.'''


@app.post('/answer/chat')
def answer_chat(payload: ChatPayload, request: Request):
    """Private chat: rewrite / extend the current answer on request. Streams 'text' events like /answer/stream."""
    _check_service(request); _require_key()
    context = payload.context or {}
    profile, _ = _answer_profile(context)
    user = (_answer_context(payload.question or '(no question yet)', context, payload.classification or {}) +
            '\n\nCURRENT ANSWER ON THE PANEL:\n' + (payload.current_answer or '(none)') + '\n\nCANDIDATE REQUEST:\n' + payload.instruction + '\n\n' + CHAT_RULES)

    def gen():
        try:
            for ev, val in _stream(ANSWER_MODEL, ANSWER_SYSTEM, [{'role': 'user', 'content': user}], max_tokens=4000,
                                   effort=DIFFICULTY_EFFORT['medium'], profile=profile, fast=True):
                if ev == 'text': yield _sse({'type': 'text', 'text': val})
                elif ev == 'meta': yield _sse({'type': 'meta', 'stage': 'chat', **val})
                elif ev == 'refusal': yield _sse({'type': 'text', 'text': '\n⚠️ The AI declined this request.'})
            yield 'data: [DONE]\n\n'
        except Exception as exc:
            yield _sse({'type': 'error', 'message': str(exc)[:600]})
    return StreamingResponse(gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


class WarmupPayload(BaseModel):
    context: dict = Field(default_factory=dict)


@app.post('/answer/warmup')
def answer_warmup(payload: WarmupPayload, request: Request):
    """Pre-write the cached system+profile prefix for the answer path (max_tokens=0, no output billed).
    Effort is part of the cached prefix, so each effort level used for live answers is warmed."""
    _check_service(request); _require_key()
    profile, _ = _answer_profile(payload.context or {})
    results = {}
    try:
        for effort in sorted(set(DIFFICULTY_EFFORT.values())):
            results[f'{ANSWER_MODEL}:{effort}'] = claude.warm(ANTHROPIC_API_KEY, ANSWER_MODEL, ANSWER_SYSTEM, profile, effort=effort, fast=True)
        results[f'{ANSWER_FAST_MODEL}:draft'] = claude.warm(ANTHROPIC_API_KEY, ANSWER_FAST_MODEL, ANSWER_SYSTEM, profile, effort='low', thinking_off=True)
    except Exception as exc:
        raise _http_error(exc)
    return {'warmed': results}


class PredictionPayload(BaseModel):
    question: str
    context: dict = Field(default_factory=dict)
    classification: dict = Field(default_factory=dict)


PreparePayload = PredictionPayload
PREDICTION_SCHEMA = {'type': 'object', 'additionalProperties': False, 'properties': {'questions': {'type': 'array', 'items': {'type': 'string'}}}, 'required': ['questions']}


@app.post('/answer/predict')
def answer_predict(payload: PredictionPayload, request: Request):
    _check_service(request); _require_key()
    system = 'Predict 2-3 likely follow-up interview questions after the current question and candidate answer. Use context, avoid generic unrelated questions. These predictions are background-only and never displayed. Do not invent project facts.'
    user = json.dumps({'current_question': payload.question, 'live_context': claude.without_profile(payload.context), 'listener_classification': payload.classification}, ensure_ascii=False)
    try:
        response = _complete(ANSWER_FAST_MODEL, system, [{'role': 'user', 'content': user}], max_tokens=600, effort='low',
                             json_schema=PREDICTION_SCHEMA, profile=claude.profile_text(payload.context), thinking_off=True)
        result = claude.json_of(response, tool_name='predicted_questions')
    except (ClaudeError, ValueError) as exc:
        raise _http_error(exc)
    return {'questions': [q.strip() for q in (result or {}).get('questions', []) if isinstance(q, str) and q.strip()][:3],
            'metrics': claude.call_metrics(response, 'predict')}


@app.post('/answer/prepare')
def answer_prepare(payload: PreparePayload, request: Request):
    _check_service(request); _require_key()
    context = payload.context or {}; cl = payload.classification or {}
    profile, notes = _answer_profile(context)
    if cl.get('topic_source') in ('project', 'project_name') and not notes: return {'answer': '⚠️ Not in your project data.'}
    try:
        response = _complete(ANSWER_FAST_MODEL, ANSWER_SYSTEM, [{'role': 'user', 'content': _answer_context(payload.question, context, cl)}],
                             max_tokens=1200, effort='low', profile=profile, thinking_off=True)
        answer = claude.text_of(response)
    except (ClaudeError, ValueError) as exc:
        raise _http_error(exc)
    return {'answer': answer, 'model': ANSWER_FAST_MODEL, 'metrics': claude.call_metrics(response, 'prepare')}


# ---------------- Agent 3: Coach ----------------
COACH_SYSTEM = """You are Agent 3, Coach for a transparent AI interview PRACTICE SESSION. Give immediate, minimal assistance; never take over the mouse/keyboard. The request type decides the help:
- quick_approach: ONLY a one-line approach in `approach` (and the same line in `text`) for the coding/design problem; leave code empty. This appears first, within a second, while the full answer is prepared.
- sub_question: answer briefly (2-5 seconds of spoken content) in text, and put one line in return_to_main telling the candidate how to return to the main answer.
- stuck: decide whether the candidate is genuinely stuck (long pause, repeated fillers, incomplete/trailing thought); if not stuck, set show=false. If stuck, give ONLY the next missed point, not a full answer, and never repeat points the candidate already explained well.
- not_started: the candidate has stayed silent after the question. Give ONLY the first point / opening sentence to start with (1-2 short lines).
- error: explain the visible error cause and fix in one line.
- coding / practical: full answer in layers - approach (one line), code, edge cases, time/space complexity. Use saved_problem / problem_test_cases / starter_code when the problem is no longer on screen; keep the starter code's function name and signature. Excel: give the formula/action; don't claim it was executed.
  Tests: turn every given test case (problem_test_cases, examples in the statement) into an entry of tests, plus 1-2 edge cases. Python: query is a call expression of your function, e.g. "two_sum([2, 7, 11, 15], 9)", and expected is a Python literal, e.g. "[0, 1]"; if the problem reads stdin, still write a function (e.g. solve(text) returning the output string) and test that. SQL: code holds CREATE TABLE + INSERT for the example tables and the answer query; each test query is the answer query and expected is a Python list of row tuples. Never invent expected values that contradict the problem.
- code_repair: fix the code using the background test result (failing calls with got vs expected); keep the same tests; return corrected code and a one-line explanation.
- typing_hint: the candidate stopped typing in the editor. Using the code around the cursor (code_context), put ONE short next step in typing_hint (at most ~8 words: the next word/line, 'Run the code', 'Ctrl+S to save', 'close the bracket on line N'). Set show=false when there is no clear, useful hint. Never write the whole solution here.
- system_design: components in drawing order (numbered), then the flow and key trade-offs, based on saved_problem / the whiteboard.
- group_discussion: discussion_points lists what each participant (speaker_N) already said. Suggest an ENTRY line, one NEW point that nobody has made yet, and a COUNTER-POINT; never repeat a point already made.
Adapt to experience_level in the profile: for a Beginner add a short comment on every step of the code and explain the approach in everyday words; for Advanced keep it concise. If the interviewer asks about a specific code line, set target_line to that line number when it is visible in the code/screen context (0 when none). Adapt to candidate_speed_wpm when supplied. Never invent candidate project details; use only the profile. Use empty strings, an empty tests array and target_line 0 for fields that do not apply."""
COACH_SCHEMA = {'type': 'object', 'additionalProperties': False, 'properties': {
    'show': {'type': 'boolean'}, 'kind': {'type': 'string'}, 'text': {'type': 'string'}, 'return_to_main': {'type': 'string'},
    'code': {'type': 'string'}, 'language': {'type': 'string', 'enum': ['python', 'sql', 'javascript', 'excel', 'none']},
    'tests': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False, 'properties': {'query': {'type': 'string'}, 'expected': {'type': 'string'}, 'description': {'type': 'string'}}, 'required': ['query', 'expected', 'description']}},
    'typing_hint': {'type': 'string'}, 'approach': {'type': 'string'}, 'edge_cases': {'type': 'string'}, 'complexity': {'type': 'string'}, 'target_line': {'type': 'integer'}},
    'required': ['show', 'kind', 'text', 'return_to_main', 'code', 'language', 'tests', 'typing_hint', 'approach', 'edge_cases', 'complexity', 'target_line']}
QUICK_COACH_TYPES = {'sub_question', 'stuck', 'not_started', 'error'}
HAIKU_COACH_TYPES = {'typing_hint', 'quick_approach'}


class CoachPayload(BaseModel):
    type: str = 'sub_question'
    text: str = ''
    main_question: str = ''
    candidate_text: str = ''
    question_id: str | None = None
    listener_event: dict = Field(default_factory=dict)
    context: dict = Field(default_factory=dict)
    force: bool = False
    strong: bool = False
    short: bool = False
    code: str = ''
    language: str = 'python'
    test_result: dict | None = None
    screen: dict | None = None


def _coach_plan(payload):
    """(model, effort, max_tokens, thinking_off) per request type."""
    if payload.strong: return COACH_STRONG_MODEL, STRONG_EFFORT, 8000, False
    if payload.short or payload.type in HAIKU_COACH_TYPES: return ANSWER_FAST_MODEL, 'low', 800, True   # tiny, frequent
    if payload.type in QUICK_COACH_TYPES: return COACH_MODEL, 'low', 3000, False                         # 2-5 s target
    hard = ((payload.listener_event or {}).get('classification') or {}).get('difficulty') in ('hard', 'trap')
    return COACH_MODEL, ('high' if hard else CODING_EFFORT), 8000, False


@app.post('/coach')
def coach(payload: CoachPayload, request: Request):
    _check_service(request); _require_key()
    model, effort, max_tokens, thinking_off = _coach_plan(payload)
    live = claude.without_profile(payload.context)
    context = {'listener': live, 'main_question': payload.main_question, 'candidate_text': payload.candidate_text,
               'screen_context': live.get('screen_context', ''), 'saved_problem': live.get('saved_problem', ''),
               'discussion_points': live.get('discussion_points', []), 'conversation_summary': live.get('conversation_summary', ''),
               'problem_test_cases': (payload.listener_event or {}).get('test_cases') or live.get('problem_test_cases') or [],
               'starter_code': (payload.listener_event or {}).get('starter_code') or live.get('starter_code', ''),
               'code': payload.code, 'language': payload.language, 'background_test': payload.test_result,
               'code_context': (payload.listener_event or {}).get('code_context') or live.get('code_context')}
    user = 'COACH REQUEST TYPE: ' + payload.type + '\nCURRENT TEXT: ' + payload.text + '\n\nCONTEXT:\n' + json.dumps(context, ensure_ascii=False)
    content = [{'type': 'text', 'text': user}] + _image_block(payload.screen)
    try:
        response = _complete(model, COACH_SYSTEM, [{'role': 'user', 'content': content}], max_tokens=max_tokens, effort=effort,
                             json_schema=COACH_SCHEMA, profile=claude.profile_text(payload.context), fast=True, thinking_off=thinking_off)
        result = claude.json_of(response, tool_name='coach_result')
    except (ClaudeError, ValueError) as exc:
        raise _http_error(exc)
    if not isinstance(result, dict): raise HTTPException(502, 'Coach model returned no structured result')
    result['model'] = response.get('model', model); result['usage'] = response.get('usage', {})
    result['metrics'] = claude.call_metrics(response, 'coach:' + payload.type)
    return result


# ---------------- Conversation memory ----------------
class MemoryPayload(BaseModel):
    summary: str = ''
    turns: list = Field(default_factory=list)


MEMORY_SYSTEM = """Maintain a concise running summary of an interview PRACTICE conversation for downstream answer agents. Merge the previous summary with the new turns. Keep: questions/topics already asked, what the candidate already said (claims, examples, projects, technologies, numbers), the current round type, and anything the interviewer asked to come back to. Keep facts exactly as said; do not invent anything. Plain text, at most about 200 words."""


@app.post('/memory/summarize')
def memory_summarize(payload: MemoryPayload, request: Request):
    _check_service(request); _require_key()
    user = 'PREVIOUS SUMMARY:\n' + (payload.summary or '(none)') + '\n\nNEW TURNS:\n' + json.dumps(payload.turns[-60:], ensure_ascii=False)
    try:
        response = _complete(ANSWER_FAST_MODEL, MEMORY_SYSTEM, [{'role': 'user', 'content': user}], max_tokens=800, effort='low', thinking_off=True)
        summary = claude.text_of(response)
    except (ClaudeError, ValueError) as exc:
        raise _http_error(exc)
    return {'summary': summary}


# ---------------- Utterance transcription (STT_PROVIDER=groq) ----------------
@app.post('/stt/transcribe')
async def stt_transcribe(request: Request, language: str = '', prompt: str = ''):
    """One utterance (WAV body) -> text via Groq Whisper. The Groq key stays on this server."""
    _check_service(request)
    if not os.getenv('GROQ_API_KEY', '').strip(): raise HTTPException(503, 'GROQ_API_KEY is not configured on the server')
    body = await request.body()
    if not body or len(body) > 24 * 1024 * 1024: raise HTTPException(413, 'Audio missing or larger than 24 MB')
    from listener_server import groq_client
    from starlette.concurrency import run_in_threadpool
    try:
        text, confidence = await run_in_threadpool(groq_client.transcribe, body, language or None, prompt or None)
    except ClaudeError as exc:
        raise _http_error(exc)
    return {'text': text, 'confidence': confidence}


# Candidate preparation and trainer session/log portal.
from trainer.router import router as trainer_router
app.include_router(trainer_router)
from listener_server.practice_extras import router as practice_router
app.include_router(practice_router)
