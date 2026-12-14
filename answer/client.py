"""Desktop Answer Agent client. Provider keys remain server-side.

Speed design (no change to what is shown, only when and how often it is computed):
  * draft once, keep it: generation starts on the first partial question with 4+ words; later
    partials never restart it; the final question restarts it only if it differs materially;
  * ready answers first: a prepared or predicted answer is shown when the Listener
    reports a confident match (paraphrases included) or on a near-exact local match;
  * the server streams a Haiku draft line and the Opus answer in parallel ('draft' -> 'replace'
    -> 'text'); the panel shows whichever is available;
  * follow-up prediction runs only while it actually gets used (adaptive gate);
  * every stage is logged (first visible word, source, per-call timing/cache) for latency reports.
"""
import json, os, threading, time, urllib.request, urllib.error
from answer.payload import compact_context, screen_attachment
from answer.net import urlopen_retry, describe_error
from answer.matching import candidates as match_candidates_for, same_question
from answer import actions as quick
from dotenv import load_dotenv
load_dotenv()

REPEAT_LINE = '🔁 Ask: "Sorry, could you please repeat that?"'
DRAFT_MIN_WORDS = 4
READY_MATCH_LEVELS = {'high'}


def low_confidence_threshold():
    try: return float(os.getenv('STT_LOW_CONFIDENCE', '0.65'))
    except ValueError: return 0.65


def needs_screen_image(classification, context, mode='normal'):
    if mode in ('strong', 'retry'): return True
    if (classification or {}).get('round_type') not in ('practical', 'system_design'): return False
    known = (context.get('saved_problem') or (classification or {}).get('problem_statement') or '').strip()
    return not known


class PredictionGate:
    """Keeps follow-up prediction only while its answers are actually used.
    ANSWER_PREDICTION=auto (default) | on | off."""
    def __init__(self, mode=None, min_rounds=8, min_hit_rate=0.15):
        self.mode = (mode or os.getenv('ANSWER_PREDICTION', 'auto')).strip().lower()
        self.min_rounds, self.min_hit_rate = min_rounds, min_hit_rate
        self.rounds = 0; self.hits = 0; self._lock = threading.Lock()

    def allowed(self):
        if self.mode == 'off': return False
        if self.mode == 'on': return True
        with self._lock: return self.rounds < self.min_rounds or self.hits / max(1, self.rounds) >= self.min_hit_rate

    def record_round(self):
        with self._lock: self.rounds += 1

    def record_hit(self):
        with self._lock: self.hits += 1

    def stats(self):
        with self._lock: return {'rounds': self.rounds, 'hits': self.hits, 'enabled': self.allowed() if self.mode == 'auto' else self.mode == 'on'}


class AnswerAgent:
    def __init__(self, callback=None, endpoint=None, context_provider=None, log=None, prediction_gate=None):
        self.endpoint = (endpoint or os.getenv('LISTENER_API_URL', 'http://127.0.0.1:8765')).rstrip('/')
        self.callback = callback; self.context_provider = context_provider; self.log = log
        self._lock = threading.RLock(); self._qid = None; self._question = ''; self._classification = {}
        self._cancel = threading.Event(); self._worker = None
        self._answer = ''; self._visible = False; self._mode = 'normal'; self._last_question = ''; self._generated = False
        self._cache = {}; self._is_final_question = False; self._prediction_started = set()
        self._candidate_text = ''; self._candidate_parts = []; self._candidate_partial = ''
        self._low_confidence = False; self._source = 'live'; self._first_visible = set(); self._final_started = False
        self._bank = None; self._predicted = {}; self._candidate_map = {}
        # quick buttons: current buttons, results per (question, button), predictions made after each question
        self._buttons = []; self._button_qid = None; self._results = {}; self._predicted_for = {}; self._active_action = None
        self._base = None   # the previous question, its answer and its button results (for spoken follow-ups)
        self.preload = os.getenv('QUICK_PRELOAD', 'on').strip().lower() not in ('0', 'off', 'false', 'no')
        self.gate = prediction_gate or PredictionGate()

    # ---------- display ----------
    def _show(self, answer):
        """Display an answer; when speech recognition was unsure, suggest asking to repeat first."""
        if self._low_confidence: answer = REPEAT_LINE + '\n' + (answer or '')
        if answer and self._qid not in self._first_visible and self.log:
            self._first_visible.add(self._qid)
            self.log.log('answer_first_visible', question_id=self._qid, source=self._source,
                         draft=not self._final_started and self._source == 'live')
        self._notify('answer', answer)

    @staticmethod
    def _is_low_confidence(event):
        value = event.get('stt_confidence')
        return isinstance(value, (int, float)) and value < low_confidence_threshold()

    # ---------- ready answers (prepared bank + predicted) ----------
    def set_prepared_bank(self, bank):
        with self._lock: self._bank = [x for x in (bank or []) if isinstance(x, dict)]

    def _prepared_bank(self):
        if self._bank is not None: return self._bank
        context = self.context_provider() if self.context_provider else {}
        return [x for x in (context.get('prepared_questions') or []) if isinstance(x, dict)]

    def match_candidates(self, text):
        """Close prepared/predicted questions for the Listener's matching (no AI call here)."""
        items = []; mapping = {}
        for i, item in enumerate(self._prepared_bank()):
            q = (item.get('question') or item.get('q') or '').strip(); a = (item.get('answer') or item.get('ready_answer') or '').strip()
            if q and a: items.append((f'p{i}', q)); mapping[f'p{i}'] = ('prepared', q, a)
        with self._lock: predicted = list(self._predicted.items())
        for n, (key, entry) in enumerate(predicted):
            items.append((f'f{n}', entry['question'])); mapping[f'f{n}'] = ('predicted', entry['question'], entry['answer'])
        found = match_candidates_for(text, items)
        with self._lock: self._candidate_map = {c['id']: mapping[c['id']] for c in found}
        return found

    def _matched_ready(self, classification):
        cid = (classification or {}).get('matched_candidate_id') or ''
        if not cid or (classification or {}).get('match_confidence') not in READY_MATCH_LEVELS: return None
        with self._lock: return self._candidate_map.get(cid)

    def _local_ready(self, question):
        """Exact / near-exact match without the Listener (prepared bank and predicted answers)."""
        from difflib import SequenceMatcher
        target = self._cache_key(question)
        if not target: return None
        target_tokens = set(target.split()); best = None; best_score = 0.0
        entries = [('prepared', (x.get('question') or x.get('q') or '').strip(), (x.get('answer') or x.get('ready_answer') or '').strip()) for x in self._prepared_bank()]
        with self._lock: entries += [('predicted', e['question'], e['answer']) for e in self._predicted.values()]
        for source, q, a in entries:
            if not q or not a: continue
            key = self._cache_key(q)
            if key == target: return source, q, a
            tokens = set(key.split())
            score = max(SequenceMatcher(None, target, key).ratio(), len(target_tokens & tokens) / max(1, len(target_tokens | tokens)))
            if score > best_score: best, best_score = (source, q, a), score
        return best if best_score >= 0.90 and len(target_tokens) >= 4 else None

    # ---------- listener events ----------
    def on_listener_event(self, event):
        kind = event.get('event')
        speech = (event.get('classification') or {}).get('speech_type')
        if kind == 'question_partial':
            if speech != 'sub_question': self._on_partial(event)
        elif kind == 'question_committed':
            if speech != 'sub_question': self._on_committed(event)
        elif kind == 'question_hint':
            # Question words in a finished sentence: start drafting now; the classification follows.
            self.start_question(event, show=False, final=True)
        elif kind == 'question_hint_cancelled':
            self.cancel(event.get('question_id'))
        elif kind == 'candidate_partial':
            self._candidate_partial = event.get('text', '')
            self._candidate_text = ' '.join(self._candidate_parts + [self._candidate_partial]).strip()
            self._notify('candidate', self._candidate_text)
        elif kind == 'candidate_turn':
            text = event.get('text', '')
            if text: self._candidate_parts.append(text)
            self._candidate_partial = ''; self._candidate_text = ' '.join(self._candidate_parts).strip()
            self._notify('candidate', self._candidate_text)
        elif kind == 'question_ready':
            with self._lock:
                if event.get('question_id') != self._qid: return
                self._visible = True
            with self._lock: has_worker = bool(self._worker and self._worker.is_alive())
            if not has_worker and not self._generated: self.start_question(event, show=True, final=True)
            elif self._answer: self._show(self._answer)
        elif kind == 'question_cancelled': self.cancel(event.get('question_id'))

    def _on_partial(self, event):
        qid = event.get('question_id'); text = (event.get('text') or '').strip()
        if self._matched_ready(event.get('classification')):
            with self._lock: already = qid == self._qid and self._source in ('prepared', 'predicted')
            if not already: self.start_question(event, show=False, final=False)
            return
        with self._lock: started = qid == self._qid and bool(self._question)
        if started: return                       # never restart on later partials (no churn)
        if len(text.split()) >= DRAFT_MIN_WORDS or self._follow_up_ready(text): self.start_question(event, show=False, final=False)

    def _follow_up_ready(self, text):
        """A short spoken follow-up ("code example dikhao") whose button result is already prepared."""
        with self._lock:
            base = self._results and {'qid': self._qid, 'question': self._last_question, 'answer': self._answer, 'results': self._results}
        if not base: return False
        aid = quick.follow_up_action(text, base['question'], base['answer'])
        return bool(aid and (base['qid'], aid) in base['results'])

    def _on_committed(self, event):
        qid = event.get('question_id'); text = (event.get('text') or '').strip()
        ready = self._matched_ready(event.get('classification'))
        with self._lock:
            keep = bool(not ready and qid == self._qid and self._question and same_question(text, self._question))
            if keep:
                self._is_final_question = True
                if self._is_low_confidence(event): self._low_confidence = True
                generated = self._generated; answer = self._answer; token = self._cancel; classification = self._classification
        if keep:
            if self.log: self.log.log('answer_draft_kept', question_id=qid, draft_question=self._question, final_question=text)
            if generated and answer: self._maybe_predict(qid, text, classification, token)
            return
        self.start_question(event, show=False, final=True)

    # ---------- generation ----------
    def start_question(self, event, show=False, mode='normal', final=False, force=False):
        qid = event.get('question_id'); question = (event.get('text') or '').strip()
        classification = event.get('classification') or {}
        if not question or classification.get('speech_type') in ('instruction', 'small_talk', 'statement'): return
        ready_hit = None
        with self._lock:
            self._cancel.set(); self._cancel = threading.Event(); token = self._cancel
            visible = show or (qid == self._qid and self._visible)
            self._roll_results(qid)   # button results belong to the previous answer (kept for spoken follow-ups)
            self._qid = qid; self._question = question; self._classification = classification; self._answer = ''
            self._visible = visible; self._mode = mode; self._generated = False; self._final_started = False
            self._last_question = question; self._is_final_question = final
            if not force: self._low_confidence = self._is_low_confidence(event)
            cacheable = self._cacheable(question, classification)
            cached = None if (force or self._low_confidence or not cacheable) else self._cache.get(self._cache_key(question))
            if cached is not None:
                self._answer = cached; self._generated = True; self._source = 'cache'; self._worker = None
                if self.log: self.log.log('answer_cache_hit', question_id=qid, question=question)
            else:
                if not force and not self._low_confidence:
                    ready_hit = self._matched_ready(classification) or self._local_ready(question)
                adopted = None if (ready_hit or force or self._low_confidence) else self._adopt(qid, question, token)
                if adopted: pass
                elif ready_hit:
                    source, matched_q, answer = ready_hit
                    self._answer = answer; self._generated = True; self._worker = None; self._source = source; self._final_started = True
                    if source == 'predicted': self.gate.record_hit()
                    if self.log: self.log.log('ready_answer_hit', question_id=qid, question=question, matched_question=matched_q, source=source,
                                              via='listener' if self._matched_ready(classification) else 'local')
                else:
                    self._source = 'live'
                    self._worker = threading.Thread(target=self._generate, args=(qid, question, classification, token, mode), daemon=True, name='AnswerAgent')
                    self._worker.start()
        self._notify('clear', {'question_id': qid, 'text': question})
        self._notify('status', {'prepared': 'Prepared answer ready', 'predicted': 'Predicted answer ready', 'cache': 'Answer ready',
                                'button': 'Answer ready' if self._generated else 'Answering…'}.get(self._source, 'Thinking…'))
        if self._source != 'live' and self._visible and self._answer: self._show(self._answer)
        if mode == 'normal' or qid != self._button_qid: self._refresh_buttons(qid)
        if self._source != 'live' and self._generated: self._after_answer(qid, token)

    def _roll_results(self, qid):
        """New question: the old question's button results become the 'base' a spoken follow-up can use; anything
        older is stopped. Same question restarted: its own (now outdated) button results are stopped. Lock held."""
        if qid != self._qid and getattr(self, '_keep_base', False) and self._base is not None:
            for entry in self._results.values(): entry['stop'].set()
        elif qid != self._qid:
            for entry in ((self._base or {}).get('results') or {}).values():
                if entry['adopted_by'] != qid: entry['stop'].set()
            self._base = {'qid': self._qid, 'question': self._last_question, 'answer': self._answer, 'results': self._results}
        else:
            for entry in self._results.values(): entry['stop'].set()
        self._results = {}; self._active_action = None; self._keep_base = False

    @staticmethod
    def _cacheable(question, classification):
        """Only stand-alone questions are remembered by their words; 'can you give an example?' means something
        different after every question."""
        speech = (classification or {}).get('speech_type')
        return speech not in ('follow_up', 'sub_question') and not quick.intent_of(question) or len(question.split()) > 12 and speech == 'new_question'

    def cancel(self, qid=None):
        with self._lock:
            if qid and qid != self._qid: return
            self._cancel.set(); self._visible = False; self._answer = ''; self._question = ''
            for entry in ((self._base or {}).get('results') or {}).values():
                if entry['adopted_by'] == self._qid: entry['adopted_by'] = None   # a false start gives the result back
            self._keep_base = True   # the next question follows the last real answer, not this false start
        self._notify('clear', {'question_id': qid})

    def hotkey(self, mode):
        with self._lock: qid, q, cl = self._qid, self._last_question, self._classification
        if not q: return
        self.start_question({'question_id': qid, 'text': q, 'classification': cl}, show=True, mode=mode, force=True)

    def _generate(self, qid, question, classification, token, mode):
        context = self.context_provider() if self.context_provider else {}
        payload = {'question_id': qid, 'question': question, 'classification': classification, 'context': compact_context(context), 'mode': mode}
        passages = self._passages(context, question)
        if passages: payload['context']['reference_passages'] = passages   # only the relevant parts of prep documents
        # The screen normally travels as TEXT (background screen reading + the saved problem), which is small and
        # fast. The image itself (a few hundred KB upload) is attached only for a stronger retry, or for a
        # coding / system-design question whose problem text is not known yet.
        if needs_screen_image(classification, context, mode):
            attachment = screen_attachment(context.get('screen_file'))
            if attachment: payload['screen'] = attachment
        if self._low_confidence: payload['classification'] = {**classification, 'stt_low_confidence': True}
        headers = {'Content-Type': 'application/json'}
        service = os.getenv('LISTENER_SERVER_TOKEN', '')
        if service: headers['Authorization'] = 'Bearer ' + service
        body = json.dumps(payload, ensure_ascii=False).encode()
        make = lambda: urllib.request.Request(self.endpoint + '/answer/stream', data=body, headers=headers, method='POST')
        on_retry = lambda attempt, exc: self._notify('status', 'Connection problem – retrying…')
        started = time.monotonic()
        try:
            # Retries cover internet drops / server restarts before the answer starts streaming.
            with urlopen_retry(make, timeout=90, attempts=3, on_retry=on_retry, should_stop=token.is_set) as resp:
                for raw in resp:
                    if token.is_set(): return
                    line = raw.decode('utf-8', errors='replace').strip()
                    if not line.startswith('data:'): continue
                    data = line[5:].strip()
                    if data == '[DONE]': break
                    try: packet = json.loads(data)
                    except json.JSONDecodeError: continue
                    ptype = packet.get('type')
                    if ptype in ('text', 'draft', 'replace'):
                        with self._lock:
                            if token.is_set() or qid != self._qid: return
                            if ptype == 'replace': self._answer = ''; self._final_started = True
                            elif ptype == 'draft':
                                if self._final_started: continue
                                self._answer += packet.get('text', '')
                            else:
                                self._final_started = True; self._answer += packet.get('text', '')
                            visible = self._visible; answer = self._answer
                        if visible and ptype != 'replace': self._show(answer)
                    elif ptype == 'meta':
                        if self.log: self.log.log('ai_call', question_id=qid, kind='answer_' + str(packet.get('stage')),
                                                  **{k: packet.get(k) for k in ('model', 'first_token_ms', 'total_ms', 'usage', 'speed')})
                    elif ptype == 'error':
                        if packet.get('draft_kept') and self._answer:
                            if self.log: self.log.log('answer_error', question_id=qid, error=packet.get('message'), draft_kept=True)
                        else:
                            raise RuntimeError(packet.get('message', 'Answer API error'))
            with self._lock:
                if token.is_set() or qid != self._qid: return
                answer = self._answer; visible = self._visible; self._generated = True; is_final = self._is_final_question
            if answer and not self._low_confidence and self._cacheable(question, classification): self._cache[self._cache_key(question)] = answer
            if visible: self._show(answer)
            self._notify('status', 'Answer ready')
            if self.log: self.log.log('answer_completed', question_id=qid, question=question, answer=answer, mode=mode,
                                      source='live', total_ms=int((time.monotonic() - started) * 1000))
            if is_final and answer: self._maybe_predict(qid, question, classification, token, context)
            if answer: self._after_answer(qid, token)
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError): exc = RuntimeError(describe_error(exc, 'Answer server'))
            if not token.is_set():
                self._notify('error', str(exc))
                if self.log: self.log.log('answer_error', question_id=qid, error=str(exc))

    def _passages(self, context, question):
        docs = context.get('documents') or []
        if not docs: return ''
        key = tuple((d.get('name'), len(d.get('text', ''))) for d in docs)
        if getattr(self, '_doc_key', None) != key:
            from answer.rag import DocumentIndex
            self._doc_index, self._doc_key = DocumentIndex(docs), key
        return self._doc_index.search(question)

    # ---------- private chat ----------
    def chat(self, instruction):
        """Typed request during the session ("make it shorter", "an example from my last project")."""
        instruction = (instruction or '').strip()
        if not instruction: return None
        with self._lock:
            self._cancel.set(); self._cancel = threading.Event(); token = self._cancel
            question, current, classification, qid = self._last_question, self._answer, self._classification, self._qid
            self._visible = True; self._low_confidence = False
        context = self.context_provider() if self.context_provider else {}
        payload = {'instruction': instruction, 'question': question, 'current_answer': current, 'classification': classification,
                   'context': compact_context(context)}
        passages = self._passages(context, instruction + ' ' + (question or ''))
        if passages: payload['context']['reference_passages'] = passages
        if self.log: self.log.log('answer_chat_request', question_id=qid, instruction=instruction)
        self._notify('status', 'Thinking…')

        def run():
            headers = {'Content-Type': 'application/json'}
            if os.getenv('LISTENER_SERVER_TOKEN'): headers['Authorization'] = 'Bearer ' + os.getenv('LISTENER_SERVER_TOKEN', '')
            body = json.dumps(payload, ensure_ascii=False).encode()
            make = lambda: urllib.request.Request(self.endpoint + '/answer/chat', data=body, headers=headers, method='POST')
            started = False
            try:
                with urlopen_retry(make, timeout=90, attempts=2, should_stop=token.is_set) as resp:
                    for raw in resp:
                        if token.is_set(): return
                        line = raw.decode('utf-8', errors='replace').strip()
                        if not line.startswith('data:') or line[5:].strip() == '[DONE]': continue
                        try: packet = json.loads(line[5:].strip())
                        except json.JSONDecodeError: continue
                        if packet.get('type') == 'text':
                            with self._lock:
                                if token.is_set(): return
                                if not started: self._answer = ''; started = True
                                self._answer += packet.get('text', ''); answer = self._answer
                            self._show(answer)
                        elif packet.get('type') == 'error': raise RuntimeError(packet.get('message'))
                with self._lock: self._generated = True; answer = self._answer
                self._notify('status', 'Answer ready')
                if self.log: self.log.log('answer_chat_completed', question_id=qid, instruction=instruction, answer=answer)
            except Exception as exc:
                if not token.is_set():
                    self._notify('error', describe_error(exc, 'Chat') if isinstance(exc, urllib.error.HTTPError) else str(exc))
        thread = threading.Thread(target=run, daemon=True, name='AnswerChat'); thread.start(); return thread

    # ---------- quick buttons (Explain simply · More detail · 3 recommended · smart extras) ----------
    def _refresh_buttons(self, qid):
        context = self.context_provider() if self.context_provider else {}
        with self._lock:
            if qid != self._qid: return
            question, classification, answer = self._question or self._last_question, self._classification, self._answer
            predicted = list(self._predicted_for.get(qid, []))
        buttons = quick.buttons(classification, question, answer, context.get('experience_level', ''),
                                context.get('custom_vocab') or (), predicted)
        with self._lock:
            if qid != self._qid: return
            self._buttons, self._button_qid = buttons, qid
        self._notify('actions', {'question_id': qid, 'buttons': [{'id': b['id'], 'label': b['label']} for b in buttons]})

    def _after_answer(self, qid, token):
        """Once an answer exists: refresh the buttons (adds 'What is X?') and pre-load the top recommended one."""
        self._refresh_buttons(qid)
        if not self.preload: return
        with self._lock:
            if qid != self._qid or token.is_set(): return
            top = next((b for b in self._buttons[len(quick.FIXED):] if not b['id'].startswith(('predicted:', 'term:'))), None)
        if top: self.run_action(top['id'], visible=False)

    def run_action_index(self, index):
        """Hotkey Ctrl+Shift+1..5 -> button 1..5."""
        with self._lock: buttons = list(self._buttons)
        if 0 <= index < len(buttons): return self.run_action(buttons[index]['id'])
        return None

    def show_answer_tab(self):
        with self._lock: self._active_action = None

    def run_action(self, action_id, visible=True):
        """Run one quick button. Results become panel tabs; a pre-loaded or finished result is shown instantly."""
        with self._lock:
            qid = self._qid; button = next((b for b in self._buttons if b['id'] == action_id), None)
            if not button or qid is None: return None
            key = (qid, action_id); result = self._results.get(key); preloaded = bool(result and result.get('preload'))
            if visible: self._active_action = action_id
            snapshot = None
            if result:
                result['visible'] = result['visible'] or visible; snapshot = dict(result)
            elif action_id.startswith('predicted:'):
                result = self._results[key] = self._entry(qid, button, visible, text=button['answer'], done=True)
                snapshot = dict(result)
        if visible and self.log: self.log.log('answer_action', question_id=qid, action=action_id, label=button['label'],
                                              preloaded=preloaded, instant=bool(snapshot and snapshot['done']))
        if snapshot is None: return self._start_action(qid, button, visible)
        if visible: self._tab(qid, action_id, button['label'], snapshot['text'], snapshot['done'])
        return snapshot.get('thread')

    @staticmethod
    def _entry(qid, button, visible, text='', done=False):
        return {'qid': qid, 'id': button['id'], 'label': button['label'], 'text': text, 'done': done, 'visible': visible,
                'preload': not visible, 'thread': None, 'stop': threading.Event(), 'adopted_by': None, 'adopt_token': None}

    def _tab(self, qid, action_id, label, text, done):
        with self._lock: active = self._active_action == action_id
        self._notify('tab', {'question_id': qid, 'id': action_id, 'label': label, 'text': text, 'done': done, 'active': active})

    def _start_action(self, qid, button, visible):
        with self._lock:
            question, current, classification = self._last_question, self._answer, self._classification
            entry = self._results[(qid, button['id'])] = self._entry(qid, button, visible)
        context = self.context_provider() if self.context_provider else {}
        payload = {'instruction': f"[{button['label']}] {button['instruction']}", 'question': question, 'current_answer': current,
                   'classification': classification, 'context': compact_context(context)}
        passages = self._passages(context, question or '')
        if passages: payload['context']['reference_passages'] = passages
        if visible: self._tab(qid, button['id'], button['label'], '', False)
        thread = threading.Thread(target=self._run_action_stream, args=(entry, payload), daemon=True, name='QuickAction')
        entry['thread'] = thread; thread.start()
        return thread

    def _publish(self, entry):
        """Send a button's text where it belongs now: the main answer (the interviewer asked for it) or its tab."""
        with self._lock:
            adopted = entry['adopted_by'] is not None and entry['adopted_by'] == self._qid
            if adopted: self._answer = entry['text']; show = self._visible; text = self._answer
            else: show = entry['visible'] and entry['qid'] == self._qid; text = entry['text']
        if adopted:
            if show: self._show(text)
        elif show: self._tab(entry['qid'], entry['id'], entry['label'], text, entry['done'])

    def _run_action_stream(self, entry, payload):
        started = time.monotonic()
        try:
            for text in self._stream_chat(payload, entry['stop']):
                with self._lock:
                    if entry['stop'].is_set(): break
                    entry['text'] += text
                self._publish(entry)
            with self._lock:
                if entry['stop'].is_set():
                    if self._results.get((entry['qid'], entry['id'])) is entry: self._results.pop((entry['qid'], entry['id']))
                    return
                entry['done'] = True; adopted_by = entry['adopted_by']
            self._publish(entry)
            if self.log: self.log.log('answer_action_completed', question_id=entry['qid'], action=entry['id'], label=entry['label'],
                                      answer=entry['text'], preload=entry['preload'], total_ms=int((time.monotonic() - started) * 1000))
            if adopted_by is not None: self._finish_adopted(entry)
        except Exception as exc:
            with self._lock:
                if self._results.get((entry['qid'], entry['id'])) is entry: self._results.pop((entry['qid'], entry['id']))
                show = entry['visible'] or entry['adopted_by'] == self._qid
            if show and not entry['stop'].is_set():
                self._notify('error', describe_error(exc, entry['label']) if isinstance(exc, urllib.error.HTTPError) else str(exc))
            if self.log: self.log.log('answer_action_error', question_id=entry['qid'], action=entry['id'], error=str(exc))

    def _adopt(self, qid, question, token):
        """The interviewer asked out loud for a button about the previous answer ("give me a code example of this"):
        use the prepared / running result as the answer right away instead of starting a new AI call. Lock held."""
        base = self._base or {}
        aid = quick.follow_up_action(question, base.get('question', ''), base.get('answer', ''))
        entry = (base.get('results') or {}).get((base.get('qid'), aid)) if aid else None
        if not entry or entry['stop'].is_set() or (entry['adopted_by'] not in (None, qid)): return None
        entry['adopted_by'] = qid; entry['adopt_token'] = token
        self._answer = entry['text']; self._source = 'button'; self._final_started = True
        self._generated = entry['done']; self._worker = None if entry['done'] else entry['thread']
        if self.log: self.log.log('button_answer_hit', question_id=qid, question=question, action=aid,
                                  from_question=base.get('question', ''), ready=entry['done'])
        return entry

    def _finish_adopted(self, entry):
        qid = entry['adopted_by']
        with self._lock:
            if qid != self._qid: return
            self._generated = True; self._answer = entry['text']; visible = self._visible; answer = self._answer; question = self._question
        if visible: self._show(answer)
        self._notify('status', 'Answer ready')
        if self.log: self.log.log('answer_completed', question_id=qid, question=question, answer=answer, mode='normal', source='button', total_ms=0)
        self._after_answer(qid, entry['adopt_token'])

    def _stream_chat(self, payload, token):
        headers = {'Content-Type': 'application/json'}
        if os.getenv('LISTENER_SERVER_TOKEN'): headers['Authorization'] = 'Bearer ' + os.getenv('LISTENER_SERVER_TOKEN', '')
        body = json.dumps(payload, ensure_ascii=False).encode()
        make = lambda: urllib.request.Request(self.endpoint + '/answer/chat', data=body, headers=headers, method='POST')
        with urlopen_retry(make, timeout=90, attempts=2, should_stop=token.is_set) as resp:
            for raw in resp:
                if token.is_set(): return
                line = raw.decode('utf-8', errors='replace').strip()
                if not line.startswith('data:') or line[5:].strip() == '[DONE]': continue
                try: packet = json.loads(line[5:].strip())
                except json.JSONDecodeError: continue
                if packet.get('type') == 'text': yield packet.get('text', '')
                elif packet.get('type') == 'error': raise RuntimeError(packet.get('message'))

    # ---------- follow-up prediction ----------
    def _maybe_predict(self, qid, question, classification, token, context=None):
        if qid in self._prediction_started: return
        if (classification or {}).get('speech_type') not in ('new_question', 'follow_up'): return
        if not self.gate.allowed():
            if self.log: self.log.log('answer_prediction_skipped', question_id=qid, **self.gate.stats())
            return
        self._prediction_started.add(qid); self.gate.record_round()
        if context is None: context = self.context_provider() if self.context_provider else {}
        threading.Thread(target=self._predict_followups, args=(question, classification, context, token, qid), daemon=True, name='AnswerPredictor').start()

    def _predict_followups(self, question, classification, context, token, qid=None):
        try:
            context = compact_context(context)
            result = self._post_json('/answer/predict', {'question': question, 'classification': classification, 'context': context})
            prepared = 0
            for predicted in result.get('questions', [])[:3]:
                if token.is_set(): return
                key = self._cache_key(predicted)
                if key in self._cache or key in self._predicted: continue
                reply = self._post_json('/answer/prepare', {'question': predicted, 'classification': classification, 'context': context})
                answer = (reply.get('answer') or '').strip()
                if answer:
                    with self._lock:
                        self._predicted[key] = {'question': predicted, 'answer': answer}
                        self._predicted_for.setdefault(qid, []).append({'question': predicted, 'answer': answer})
                    prepared += 1
                    if prepared == 1 and qid == self._qid: self._refresh_buttons(qid)   # 'Q: next question' button
            if self.log: self.log.log('answer_predictions_prepared', question_id=self._qid, questions=result.get('questions', []),
                                      prepared_count=prepared, gate=self.gate.stats())
        except Exception as exc:
            if self.log: self.log.log('answer_prediction_error', error=str(exc))

    # ---------- cache warm-up ----------
    def warmup(self):
        """Pre-write the server's answer prompt cache in the background at session start."""
        def run():
            try:
                context = compact_context(self.context_provider() if self.context_provider else {})
                result = self._post_json('/answer/warmup', {'context': context})
                if self.log: self.log.log('answer_cache_warmed', result=result.get('warmed'))
            except Exception as exc:
                if self.log: self.log.log('answer_cache_warm_error', error=str(exc))
        threading.Thread(target=run, daemon=True, name='AnswerWarmup').start()

    @staticmethod
    def _cache_key(question):
        import re
        return re.sub(r'[^a-z0-9]+', ' ', (question or '').lower()).strip()

    def _post_json(self, path, payload):
        headers = {'Content-Type': 'application/json'}; service = os.getenv('LISTENER_SERVER_TOKEN', '')
        if service: headers['Authorization'] = 'Bearer ' + service
        body = json.dumps(payload, ensure_ascii=False).encode()
        make = lambda: urllib.request.Request(self.endpoint + path, data=body, headers=headers, method='POST')
        with urlopen_retry(make, timeout=60, attempts=2) as r: result = json.loads(r.read().decode())
        if self.log and isinstance(result, dict) and result.get('metrics'): self.log.log('ai_call', **result['metrics'])
        return result

    def _notify(self, kind, value):
        if self.callback:
            try: self.callback(kind, value)
            except Exception: pass
