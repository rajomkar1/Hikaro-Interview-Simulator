"""Conversation memory for long sessions.

Recent turns are kept verbatim; older turns are folded, in the background, into a short running
summary (topics asked, what the candidate already said, projects/technologies mentioned). Agents
receive summary + recent turns, so answers stay consistent and can link back ("As I mentioned
about indexing earlier…") without the prompt growing for two hours.
"""
import json, os, threading, urllib.request

RECENT_TURNS = 20
FOLD_BATCH = 20
MAX_SUMMARY_CHARS = 3000


class ConversationMemory:
    def __init__(self, summarizer=None, recent_turns=RECENT_TURNS, fold_batch=FOLD_BATCH, log=None, background=True):
        self.summarizer = summarizer; self.recent_turns = recent_turns; self.fold_batch = fold_batch
        self.log = log; self.background = background
        self._lock = threading.RLock(); self._turns = []; self._summary = ''; self._folding = False; self._total = 0

    def add(self, speaker, text, timestamp_ms=None, speaker_label=None, question_id=None):
        text = (text or '').strip()
        if not text: return
        turn = {'speaker': speaker, 'text': text, 'timestamp_ms': timestamp_ms}
        if speaker_label: turn['speaker_label'] = speaker_label
        if question_id: turn['question_id'] = question_id
        with self._lock:
            self._turns.append(turn); self._total += 1
            should_fold = len(self._turns) > self.recent_turns + self.fold_batch and not self._folding
            if should_fold: self._folding = True; batch = list(self._turns[:self.fold_batch]); previous = self._summary
        if should_fold:
            if self.background: threading.Thread(target=self._fold, args=(previous, batch), daemon=True, name='MemorySummarizer').start()
            else: self._fold(previous, batch)

    def _fold(self, previous, batch):
        new_summary = None
        try:
            if self.summarizer: new_summary = (self.summarizer(previous, batch) or '').strip()
        except Exception as exc:
            if self.log: self.log.log('memory_summary_error', error=str(exc))
        if not new_summary:
            # Offline fallback: keep a compact extractive note so nothing important is silently lost.
            lines = [f"{t.get('speaker_label') or t['speaker']}: {t['text'][:120]}" for t in batch]
            new_summary = (previous + '\n' if previous else '') + 'Earlier: ' + ' | '.join(lines)
        with self._lock:
            self._summary = new_summary[-MAX_SUMMARY_CHARS:]
            del self._turns[:len(batch)]
            self._folding = False
        if self.log: self.log.log('memory_summary_updated', folded_turns=len(batch), summary=self._summary)

    def summary(self):
        with self._lock: return self._summary

    def recent(self, n=None):
        with self._lock: return list(self._turns[-(n or self.recent_turns):])

    def total_turns(self):
        with self._lock: return self._total


class ServerSummarizer:
    """Calls the server's /memory/summarize endpoint (fast model, provider key stays server-side)."""
    def __init__(self, endpoint=None, timeout=30):
        self.endpoint = (endpoint or os.getenv('LISTENER_API_URL', 'http://127.0.0.1:8765')).rstrip('/'); self.timeout = timeout

    def __call__(self, previous, turns):
        from answer.net import urlopen_retry
        headers = {'Content-Type': 'application/json'}
        if os.getenv('LISTENER_SERVER_TOKEN'): headers['Authorization'] = 'Bearer ' + os.getenv('LISTENER_SERVER_TOKEN', '')
        body = json.dumps({'summary': previous, 'turns': turns}, ensure_ascii=False).encode()
        make = lambda: urllib.request.Request(self.endpoint + '/memory/summarize', data=body, headers=headers, method='POST')
        with urlopen_retry(make, timeout=self.timeout, attempts=3) as r:
            return json.loads(r.read().decode()).get('summary', '')
