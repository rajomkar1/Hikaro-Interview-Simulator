"""Prep-document search (BM25 over overlapping chunks): only the passages relevant to the current
question are sent with an answer, never whole documents. Pure Python, no vector database."""
import math, re
from collections import Counter

STOP = {'the', 'a', 'an', 'and', 'or', 'of', 'to', 'in', 'on', 'for', 'is', 'are', 'was', 'were', 'be', 'it', 'this', 'that',
        'with', 'as', 'at', 'by', 'from', 'you', 'your', 'we', 'i', 'me', 'my', 'can', 'could', 'what', 'how', 'why', 'do', 'does'}


def tokens(text):
    return [t for t in re.findall(r'[a-z0-9+#]+', (text or '').lower()) if t not in STOP and len(t) > 1]


def chunks(text, size=900, overlap=150):
    text = re.sub(r'\s+', ' ', text or '').strip()
    out, i = [], 0
    while i < len(text):
        out.append(text[i:i + size]); i += size - overlap
    return out


class DocumentIndex:
    def __init__(self, documents, k1=1.5, b=0.75):
        self.items = []
        for d in documents or []:
            for n, c in enumerate(chunks(d.get('text', ''))): self.items.append((d.get('name', 'document'), n, c, Counter(tokens(c))))
        self.k1, self.b = k1, b
        self.avg = sum(sum(t.values()) for *_, t in self.items) / max(1, len(self.items))
        self.df = Counter(term for *_, t in self.items for term in t)

    def search(self, query, budget=2500, top=4):
        q = set(tokens(query))
        if not q or not self.items: return ''
        n = len(self.items); scored = []
        for name, idx, text, tf in self.items:
            length = sum(tf.values()); score = 0.0
            for term in q & set(tf):
                idf = math.log(1 + (n - self.df[term] + 0.5) / (self.df[term] + 0.5))
                score += idf * tf[term] * (self.k1 + 1) / (tf[term] + self.k1 * (1 - self.b + self.b * length / max(1, self.avg)))
            if score > 0: scored.append((score, name, idx, text))
        scored.sort(key=lambda x: -x[0]); out = []; used = 0
        for _, name, idx, text in scored[:top]:
            if used + len(text) > budget: break
            out.append(f'[{name}] {text}'); used += len(text)
        return '\n\n'.join(out)
