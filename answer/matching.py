"""Question matching helpers (pure Python, no extra dependencies).

* candidates(): quick lexical top-k of prepared/predicted questions for a spoken question. These
  candidates go to the Listener, whose AI call (already made for every question) decides whether
  one asks the same thing - so paraphrases and Hinglish match without an extra AI call.
* same_question(): whether a final transcript is essentially the question an answer draft was
  started for (filler words / a few trailing words added), so the draft can be kept.
"""
import math, re
from difflib import SequenceMatcher

STOPWORDS = {'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'to', 'of', 'in', 'on', 'for', 'and', 'or', 'you', 'your',
             'me', 'i', 'it', 'this', 'that', 'can', 'could', 'would', 'will', 'do', 'does', 'did', 'please', 'tell', 'about',
             'what', 'how', 'why', 'with', 'so', 'just', 'okay', 'ok', 'um', 'uh', 'like', 'basically', 'actually', 'us', 'we'}
FILLERS = {'um', 'uh', 'so', 'okay', 'ok', 'like', 'basically', 'actually', 'right', 'please', 'now', 'then', 'and', 'hmm', 'just'}


def normalise(text):
    return re.sub(r'[^a-z0-9 ]+', ' ', (text or '').lower()).split()


def content_tokens(text):
    return [t for t in normalise(text) if t not in STOPWORDS and len(t) > 1]


def same_question(final_text, draft_text):
    a = [t for t in normalise(final_text) if t not in FILLERS]
    b = [t for t in normalise(draft_text) if t not in FILLERS]
    if not a or not b: return False
    if a == b: return True
    if a[:len(b)] == b and len(b) >= 4:
        # Trailing words keep the draft only if they add no content ("…key, please?"); "…in Postgres" restarts.
        return all(t in STOPWORDS or t in FILLERS for t in a[len(b):])
    return SequenceMatcher(None, ' '.join(a), ' '.join(b)).ratio() >= 0.92


def candidates(question, items, k=5):
    """items: [(id, question_text)]. Returns the k best [{'id','question'}] by IDF-weighted overlap."""
    query = set(content_tokens(question))
    if not query or not items: return []
    docs = [(i, q, set(content_tokens(q))) for i, q in items if q]
    df = {}
    for _, _, toks in docs:
        for t in toks: df[t] = df.get(t, 0) + 1
    n = len(docs)
    scored = []
    for i, q, toks in docs:
        shared = query & toks
        if not shared: continue
        score = sum(math.log(1 + n / df[t]) for t in shared) / math.sqrt(len(toks) + 1)
        scored.append((score, i, q))
    scored.sort(key=lambda x: -x[0])
    return [{'id': i, 'question': q} for _, i, q in scored[:k]]
