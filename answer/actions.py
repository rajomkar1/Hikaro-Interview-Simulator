"""Quick-action buttons on the panel ("Explain simply", "Real-life example", "Code example", ...).

Every result is short: 2-5 lines (6 max), like a spoken interview answer. Buttons:
  * 2 fixed:        Explain simply · More detail
  * 3 recommended:  chosen per question - by the Listener's AI (same call, no extra cost) or by question type
  * smart extras:   "What is <term>?" for a hard word in the answer (Beginner level) and the predicted next question
"""
import re

LENGTH = 'Keep it to 2-5 short spoken lines (6 at most, about 20 words each). First line = the direct point.'
ACTIONS = {
    'simple': ('Explain simply', 'Explain the answer again in the simplest everyday words, as if to someone new to the topic. ' + LENGTH),
    'detail': ('More detail', 'Add a little more depth: how it works and one important detail the interviewer may ask about. ' + LENGTH),
    'real_example': ('Real-life example', 'Give one real-life, non-technical example or analogy that makes this easy, then link it back in one line. ' + LENGTH),
    'code_example': ('Code example', "Give a short code example in the candidate's main language (at most 12 short lines, brief comments), then one line explaining it."),
    'technical': ('Technical details', 'Explain the technical details an interviewer expects: how it works under the hood and the key terms. ' + LENGTH),
    'compare': ('Compare', 'Compare it with the closest alternative: what each is and when to use which. ' + LENGTH),
    'project_example': ('Example from my project', "Give an example from the candidate's own projects, only from the profile / project notes; if none fits, say so in one line and give a simple example. " + LENGTH),
    'why_choice': ('Why I chose it', 'Explain why this choice was made (versus the alternatives), grounded in the profile. ' + LENGTH),
    'challenges': ('Challenges faced', 'Describe one real challenge and how it was solved, only from the profile / project notes. ' + LENGTH),
    'impact': ('Numbers / impact', 'Describe the impact, using only numbers present in the profile; otherwise describe the impact in words. ' + LENGTH),
    'star': ('STAR example', 'Answer as a short STAR story from the profile: Situation, Task, Action, Result - one line each.'),
    'personal': ('Personal example', 'Give a short personal example from the profile that answers this. ' + LENGTH),
    'confident': ('More confident', 'Rewrite the answer to sound confident and positive, same facts. ' + LENGTH),
    'line_by_line': ('Explain line by line', 'Explain the current code line by line in simple words, one short line per important line (at most 6).'),
    'dry_run': ('Dry run', 'Dry-run the code on one small example input, step by step, at most 6 short lines.'),
    'edge_cases': ('Edge cases', 'List the important edge cases and how the code handles each, at most 5 short lines.'),
    'better_approach': ('Better approach', 'Give a better or alternative approach with its time and space complexity, at most 5 short lines (code only if very short).'),
    'sql_query': ('Show the query', 'Show the SQL query for this question (at most 8 short lines) and one line explaining it.'),
    'sample_table': ('Sample table', 'Show a tiny sample table (3-4 rows) and the query result on it (at most 10 short lines), then one line explaining it.'),
    'explain_join': ('Explain the JOIN', 'Explain which JOIN is used and why, with a tiny example. ' + LENGTH),
    'components': ('Components in order', 'List the system-design components in the order to draw them, one short line each, at most 7.'),
    'scaling': ('Scaling', 'Explain how this design scales (load, data, caching, queues). ' + LENGTH),
    'tradeoffs': ('Trade-offs', 'Give the main trade-offs of this design and the alternative. ' + LENGTH),
    'entry_line': ('Entry line', 'Give a natural line to enter the group discussion, then one new point nobody has made. 2-3 lines.'),
    'counter_point': ('Counter-point', 'Give a polite counter-point to what was just said, with one reason. 2-3 lines.'),
}
FIXED = ('simple', 'detail')
RECOMMENDED = {
    'concept': ('real_example', 'code_example', 'technical', 'compare'),
    'project': ('project_example', 'why_choice', 'challenges', 'impact'),
    'hr': ('star', 'personal', 'confident'),
    'coding': ('line_by_line', 'dry_run', 'edge_cases', 'better_approach'),
    'sql': ('sql_query', 'sample_table', 'explain_join'),
    'system_design': ('components', 'scaling', 'tradeoffs'),
    'group_discussion': ('entry_line', 'counter_point', 'real_example'),
}
RECOMMENDABLE = sorted(set(a for ids in RECOMMENDED.values() for a in ids))
GLOSSARY = ('api', 'rest', 'index', 'b-tree', 'cache', 'redis', 'docker', 'kubernetes', 'recursion', 'hash map', 'hashmap', 'dictionary',
            'linked list', 'stack', 'queue', 'join', 'primary key', 'foreign key', 'normalization', 'transaction', 'acid', 'thread',
            'process', 'async', 'microservice', 'load balancer', 'oop', 'inheritance', 'polymorphism', 'encapsulation', 'lambda',
            'decorator', 'generator', 'big o', 'time complexity', 'binary search', 'regression', 'overfitting', 'gradient descent',
            'neural network', 'pandas', 'dataframe', 'vlookup', 'pivot table', 'git', 'ci/cd', 'orm', 'jwt', 'oauth', 'sql injection')


def category(classification, question=''):
    c = classification or {}; q = (question or '').lower()
    round_type = c.get('round_type'); topic = c.get('topic_source')
    if round_type == 'group_discussion': return 'group_discussion'
    if round_type == 'system_design' or 'design a ' in q or 'system design' in q: return 'system_design'
    if re.search(r'\b(sql|query|select|join|table|database schema)\b', q): return 'sql'
    if round_type == 'practical' or re.search(r'\b(write|implement|code|function|algorithm|program|reverse|sort|array|string)\b', q): return 'coding'
    if round_type == 'HR' or re.search(r'\b(yourself|strength|weakness|team|conflict|challenge you|why should we|career|hobby)\b', q): return 'hr'
    if topic in ('project', 'project_name') or re.search(r'\b(your project|in your project|you built|you used)\b', q): return 'project'
    return 'concept'


def recommend(classification, question='', ai_pick=()):
    """3 recommended action ids: the Listener's AI choice first (if valid), then the question type's defaults."""
    chosen = []
    for a in list(ai_pick or []) + list(RECOMMENDED[category(classification, question)]) + list(RECOMMENDED['concept']):
        if a in ACTIONS and a not in FIXED and a not in chosen: chosen.append(a)
        if len(chosen) == 3: break
    return chosen


def _has(term, text):
    return re.search(r'(?<![a-z0-9])' + re.escape(term) + r's?(?![a-z0-9])', text) is not None


def hard_term(answer, vocabulary=(), question=''):
    """A technical term in the answer worth a 'What is ...?' button (for Beginner level); never the word the
    question itself is about (the answer already explains that)."""
    text = ' ' + re.sub(r'\s+', ' ', (answer or '').lower()) + ' '; asked = (question or '').lower()
    for term in list(vocabulary or ()) + list(GLOSSARY):
        t = (term or '').strip().lower()
        if len(t) > 2 and _has(t, text) and not _has(t, asked): return term.strip()
    return None


def term_action(term):
    return {'id': 'term:' + term.lower(), 'label': f'What is {term}?',
            'instruction': f'Explain what "{term}" means in 1-2 very simple lines, then one line on how it fits this answer.'}


def buttons(classification, question='', answer='', level='', vocabulary=(), predicted=()):
    """Ordered buttons for the panel: fixed, recommended, then smart extras."""
    out = [{'id': a, 'label': ACTIONS[a][0], 'instruction': ACTIONS[a][1]} for a in FIXED]
    out += [{'id': a, 'label': ACTIONS[a][0], 'instruction': ACTIONS[a][1]} for a in recommend(classification, question, (classification or {}).get('suggested_actions'))]
    if (level or '').lower().startswith('beginner'):
        term = hard_term(answer, vocabulary, question)
        if term: out.append(term_action(term))
    for i, p in enumerate(list(predicted)[:1]):
        out.append({'id': f'predicted:{i}', 'label': 'Q: ' + (p['question'][:38] + ('…' if len(p['question']) > 38 else '')),
                    'instruction': '', 'answer': p['answer'], 'question': p['question']})
    return out


# ---------- the interviewer asks for a button out loud ("give me a code example of this") ----------
INTENTS = [   # checked in order; English + Hindi/Hinglish
    ('code_example', r'\b(code|coding|program|snippet|syntax)\b.*\b(example|sample|show|write|dikha\w*|likh\w*)\b|\b(show|write|give)\b.*\bcode\b|\bcode\b.*\b(dikha\w*|likh\w*)\b'),
    ('dry_run', r'\bdry[- ]?run\b|\bwalk (me|us) through (it|this|that|the code) with\b|\btrace (it|this|that)\b'),
    ('edge_cases', r'\bedge cases?\b|\bcorner cases?\b'),
    ('line_by_line', r'\bline by line\b|\beach line\b|\bwhat does (this|that|each) line\b'),
    ('better_approach', r'\b(better|optimi[sz]ed?|faster|more efficient) (approach|solution|way)\b|\bcan you optimi[sz]e\b|\bimprove (it|this|the complexity)\b'),
    ('sql_query', r'\b(write|show|give)\b.*\bquery\b'),
    ('sample_table', r'\b(sample|example) (table|data)\b'),
    ('compare', r'\b(difference|differ|compare|comparison|versus|vs\.?)\b|\bfarak\b|\bantar\b'),
    ('real_example', r'\b(real[- ]?life|real[- ]?world|practical|day[- ]to[- ]day|daily life)\b.*\b(example|use|scenario)\b|\banalogy\b'),
    ('project_example', r'\b(your|aapke|apne) (own )?projects?\b.*\b(example|use|used|where)\b|\bwhere (have|did) you used? (it|this|that)\b'),
    ('challenges', r'\bchallenges?\b|\bdifficult(y|ies)\b|\bproblems? (did )?you face\b'),
    ('why_choice', r'\bwhy (did you )?(choose|chose|pick|use|go with)\b'),
    ('scaling', r'\bscal(e|ing|able)\b'),
    ('tradeoffs', r'\btrade[- ]?offs?\b|\bpros and cons\b|\bdisadvantages?\b|\bdrawbacks?\b'),
    ('star', r'\b(specific|particular) (time|situation|example)\b|\btell me about a time\b'),
    ('simple', r'\b(simple|simpler|easy|easier|layman|plain) (words|terms|language|way)\b|\bsimpl(e|y) (mein|me)\b|\bexplain (it )?simply\b|\bin short\b'),
    ('detail', r'\b(more )?details?\b|\belaborate\b|\bdeep(er)? dive\b|\bin depth\b|\bdetail (mein|me)\b|\bmore about (it|this|that)\b'),
    ('real_example', r'\b(an|one|some|any) examples?\b|\bexample (do|dijiye|dena|batao)\b|\bfor example\b'),
]
_INTENTS = [(aid, re.compile(rx, re.I)) for aid, rx in INTENTS]
_FILLER = set('''a an the of this that it its these those for me us please can could would you your will give show tell explain
write some one any more with in on to and or about example examples code coding simple simply detail details also again
now just quickly bit little short words terms way kindly ok okay so then how what is are do does did it's
would should we they them there was were be been when where which why both two again
iska iski iske isko yeh ye ek do dijiye dikhao batao samjhao mein me hai'''.split())


def intent_of(text):
    """Which button the interviewer's words ask for, if any."""
    for aid, rx in _INTENTS:
        if rx.search(text or ''): return aid
    return None


def follow_up_action(text, previous_question, previous_answer=''):
    """The button id when the interviewer asks for it about the SAME topic ("give me a code example of this");
    None when the words bring a new topic ("give me a code example of polymorphism" after an index question)."""
    aid = intent_of(text)
    if not aid or len((text or '').split()) > 18: return None
    sources = [rx for a, rx in INTENTS if a == aid]
    pattern_words = set(re.findall(r'[a-z]+', re.sub(r'\\[a-z]', ' ', ' '.join(sources))))
    pattern_words |= {w for w in re.findall(r'[a-z0-9+#]+', (text or '').lower()) if any(re.search(rx, w, re.I) for rx in sources)}
    stems = lambda ws: {re.sub(r'(ing|es|s)$', '', w) if len(w) > 4 else w for w in ws}
    asked = stems(set(re.findall(r'[a-z0-9+#]+', (text or '').lower())) - _FILLER - pattern_words)
    known = stems(set(re.findall(r'[a-z0-9+#]+', ((previous_question or '') + ' ' + (previous_answer or '')).lower())))
    return aid if not {w for w in asked - known if len(w) > 2} else None
