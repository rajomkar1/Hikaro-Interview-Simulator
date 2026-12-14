"""Background AI Listener. It consumes live speech-to-text events, maintains live state, and logs it.

Speed design:
  * the interviewer pause is measured from when speech actually stopped (arrival time of the
    transcript, Deepgram speech_final / UtteranceEnd), never from when the sentence started;
  * acknowledgements ("okay", "nice", "accha") are transcribed and logged but not sent to the AI;
  * the classifier receives a small context (last turns + summary + a text description of the
    screen) and a few close prepared/predicted questions so it can pick a ready answer in the same call.
"""
import os, re, threading, time, uuid, queue
from collections import deque

VALID_SPEECH_TYPES = {"new_question", "sub_question", "follow_up", "instruction", "small_talk", "statement", "silence"}
# Utterances made only of these words are recorded but skipped for AI processing (user decision).
ACK_WORDS = {"ok", "okay", "okk", "okey", "k", "hmm", "hm", "mm", "mhm", "uh", "huh", "yeah", "yes", "yep", "ya", "right",
             "alright", "all", "sure", "fine", "good", "great", "nice", "cool", "perfect", "excellent", "got", "it", "i", "see",
             "understood", "correct", "thanks", "thank", "you", "wow", "interesting", "so", "and", "very", "that's", "thats",
             "accha", "achha", "acha", "theek", "thik", "hai", "haan", "han", "ha", "ji", "sahi", "badhiya", "badiya", "bahut", "ekdum"}
MAX_ACK_WORDS = 5
CONTEXT_TURNS = 6
# Echo filter: with speakers (no headphones) the microphone also hears the interviewer, so the
# "candidate" transcript repeats the interviewer's words. Such text is dropped (and logged).
ECHO_WINDOW_MS = 8000
ECHO_MIN_WORDS = 3
ECHO_MATCH = 0.7


def _words(text):
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def echo_overlap(candidate_text, interviewer_text):
    """Share of the candidate's words that appear, in order, inside the interviewer's speech."""
    from difflib import SequenceMatcher
    cand, intv = _words(candidate_text), _words(interviewer_text)
    if not cand or not intv: return 0.0
    matched = sum(block.size for block in SequenceMatcher(None, cand, intv, autojunk=False).get_matching_blocks())
    return matched / len(cand)


# Question-word speed hint: a finished sentence that clearly looks like a question starts the answer
# at once, before the AI classification returns; the classification still decides (wrong hints are cancelled).
QUESTION_HINT_RE = re.compile(
    r"\?|(^|[.!]\s+)(what|why|how|when|where|who|which|whose|can you|could you|would you|will you|should|do you|does|did you|"
    r"is it|are there|have you|has|tell me|tell us|explain|describe|walk me|walk us|give me|give an|share|talk about|define|"
    r"compare|difference between|implement|write|design|build|imagine|suppose|let's say|how about|what about|show me|show us|any example)\b", re.I)
# Hindi / Hinglish question words usually sit in the middle or at the end ("aapne Redis kyun use kiya").
HINGLISH_QUESTION_RE = re.compile(r"\b(kya|kaise|kaisa|kaisi|kyun|kyu|kyon|kaun|kab|kahan|kidhar|kitna|kitne|kitni|konsa|kaunsa|"
                                  r"batao|bataiye|bataye|samjhao|samjhaiye|samjhaye|dikhao|dikhaiye|dikhaye|likho|likhiye|likhe)\b", re.I)


def looks_like_question(text):
    text = text or ""
    return (len(re.findall(r"[a-z']+", text.lower())) >= 3 and not is_acknowledgement(text)
            and bool(QUESTION_HINT_RE.search(text) or HINGLISH_QUESTION_RE.search(text)))


def is_acknowledgement(text):
    words = re.findall(r"[a-z']+", (text or "").lower())
    return 0 < len(words) <= MAX_ACK_WORDS and all(w in ACK_WORDS for w in words) and "?" not in (text or "")

class ListenerAgent:
    def __init__(self, log, classifier=None, callback=None, silence_ms=900, update_interval=1.0, screen_provider=None,
                 no_start_ms=5000, stuck_pause_ms=2700, memory=None, final_retry_seconds=2.0, max_final_retries=5,
                 endpointing_ms=300, candidate_provider=None, min_partial_words=3):
        from .memory import ConversationMemory, ServerSummarizer
        if memory is None:
            # Injected classifiers (tests / offline replay) get an offline memory without server calls.
            memory = ConversationMemory(summarizer=ServerSummarizer() if classifier is None else None, log=log)
        if classifier is None:
            from .classifier import ListenerClassifier
            classifier = ListenerClassifier()
        self.memory = memory
        self.no_start_ms, self.stuck_pause_ms = int(no_start_ms), int(stuck_pause_ms)
        self.final_retry_seconds, self.max_final_retries = float(final_retry_seconds), int(max_final_retries)
        self.log, self.classifier, self.callback = log, classifier, callback
        self.silence_ms, self.update_interval = int(silence_ms), float(update_interval)
        self.screen_provider = screen_provider
        self.endpointing_ms, self.min_partial_words = int(endpointing_ms), int(min_partial_words)
        self.candidate_provider = candidate_provider     # text -> [{"id","question"}] close prepared/predicted questions
        self._last_interviewer_activity_ms = None        # when the interviewer was last heard (not sentence start)
        self._interviewer_speaking = False; self._speech_end_emitted = True; self._skipped_acks = 0
        self._heard_interviewer = deque(maxlen=40)       # (arrival ms, text) for the echo filter
        self.echo_filter = os.getenv("ECHO_FILTER", "true").strip().lower() not in ("0", "false", "no", "off")
        self._echo_dropped = 0
        self._hint_qid = None; self._hints = 0
        self._lock = threading.RLock(); self._q = queue.Queue(); self._stop = threading.Event(); self._worker = None; self._heartbeat_thread = None
        self._last_interviewer_ms = None; self._last_candidate_ms = None; self._last_partial = ""; self._partial_qid = None
        self._current_qid = None; self._current_question = ""; self._question_state = "idle"
        self._round = "unknown"; self._last_candidate = ""; self._candidate_speaking = False
        self._recent_interviewer = deque(maxlen=12); self._candidate_history = deque(maxlen=20)
        self._context = {"project_names": [], "job_domain_terms": [], "resume_facts": [], "project_notes": [], "job_description": ""}
        self._last_classification = None; self._last_screen = None; self._last_classified_partial = ""
        self._last_classify_time = 0.0; self._last_state_heartbeat = 0.0
        self._candidate_has_responded = False; self._candidate_stuck_emitted = False; self._candidate_last_activity_wall = None
        self._question_ready_wall = None; self._not_started_emitted = False; self._question_confidence = None
        self._discussion = deque(maxlen=30)          # group discussion: who said what (speaker labels)
        self._saved_problem = ""; self._problem_history = deque(maxlen=5)   # problem text saved on first sight
        self._pending_final = None; self._pending_retry_at = 0.0             # final utterance waiting for network

    def set_context(self, **context):
        with self._lock:
            for key, value in context.items():
                if key in self._context and value is not None: self._context[key] = value

    def start(self):
        if self._worker and self._worker.is_alive(): return
        self._stop.clear(); self._worker = threading.Thread(target=self._run, name="AIListener", daemon=True); self._worker.start()
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, name="ListenerHeartbeat", daemon=True); self._heartbeat_thread.start()
        self._emit("listener_started", timestamp_ms=self.log.now_ms())

    def stop(self):
        self._stop.set(); self._q.put(None)
        if self._worker: self._worker.join(timeout=12)
        if self._heartbeat_thread: self._heartbeat_thread.join(timeout=2)
        self._emit("listener_stopped", timestamp_ms=self.log.now_ms())

    def _note_interviewer_activity(self, event):
        """Called on arrival (STT thread), so a busy classifier never delays the pause timer."""
        now = self.log.now_ms()
        with self._lock:
            self._heard_interviewer.append((now, event.get("text") or ""))
            if event.get("is_final") and event.get("speech_final", True):
                # Deepgram decides speech ended after `endpointing_ms` of silence: the speech stopped that long ago.
                end_ms = max(self._last_interviewer_activity_ms or 0, now - self.endpointing_ms)
                self._last_interviewer_activity_ms = end_ms; self._interviewer_speaking = False
                if not self._speech_end_emitted:
                    self._speech_end_emitted = True
                    self._emit("interviewer_speech_end", timestamp_ms=end_ms, text=event.get("text", ""))
            else:
                self._last_interviewer_activity_ms = now; self._interviewer_speaking = True; self._speech_end_emitted = False

    def _on_marker(self, event):
        if event.get("speaker") != "interviewer": return
        now = self.log.now_ms()
        with self._lock:
            if event.get("event") == "speech_started":
                self._interviewer_speaking = True; self._last_interviewer_activity_ms = now; self._speech_end_emitted = False
            elif event.get("event") == "utterance_end":
                self._interviewer_speaking = False
                if not self._speech_end_emitted:
                    self._speech_end_emitted = True
                    self._emit("interviewer_speech_end", timestamp_ms=self._last_interviewer_activity_ms or now, source="utterance_end")

    def on_transcript(self, event):
        """Non-blocking callback: STT receiver never waits for the LLM."""
        event = dict(event)
        if event.get("marker"):
            self._on_marker(event); return None
        if event.get("speaker") == "interviewer" and (event.get("text") or "").strip():
            self._note_interviewer_activity(event)
        if event.get("speaker") == "candidate":
            self._process_candidate(event)
            return None
        if not event.get("is_final"):
            # Coalesce replaceable interim updates so an LLM call cannot build a stale backlog.
            retained=[]
            try:
                while True:
                    old=self._q.get_nowait()
                    if old is not None and not (old.get("speaker")==event.get("speaker") and not old.get("is_final")):
                        retained.append(old)
            except queue.Empty: pass
            for old in retained: self._q.put(old)
        else:
            # A final utterance supersedes queued interim updates for the same source.
            retained=[]
            try:
                while True:
                    old=self._q.get_nowait()
                    if old is not None and not (old.get("speaker")==event.get("speaker") and not old.get("is_final")):
                        retained.append(old)
            except queue.Empty: pass
            for old in retained: self._q.put(old)
        self._q.put(event); return None

    def _run(self):
        while True:
            try: event = self._q.get(timeout=0.1)
            except queue.Empty:
                if self._stop.is_set(): break
                self._heartbeat(); continue
            if event is None: break
            self._process(event)

    def _heartbeat_loop(self):
        while not self._stop.wait(1.0):
            self._heartbeat()

    def process_now(self, event):
        """Synchronous hook for tests and deterministic offline event replay."""
        event = dict(event)
        if event.get("marker"): self._on_marker(event); return self.snapshot()
        if event.get("speaker") == "interviewer" and (event.get("text") or "").strip(): self._note_interviewer_activity(event)
        self._process(event); return self.snapshot()

    def _process(self, event):
        speaker = event.get("speaker", "unknown"); text = (event.get("text") or "").strip()
        if not text: return
        ts = int(event.get("timestamp_ms", self.log.now_ms())); final = bool(event.get("is_final"))
        if speaker == "candidate":
            self._process_candidate(event)
            return
        if speaker != "interviewer": return
        with self._lock:
            self._last_interviewer_ms = ts; self._last_partial = text
        if is_acknowledgement(text):
            # Recorded (transcript, log, memory) but not sent to the AI.
            if final:
                with self._lock: self._skipped_acks += 1
                c = self._normalize({"speech_type": "small_talk", "round_type": self._round, "difficulty": "easy", "confidence": "high",
                                     "reason": "acknowledgement - recorded, AI processing skipped", "source": "skip_rule"})
                self._emit("acknowledgement_skipped", text=text, timestamp_ms=ts)
                self._apply_classification(text, ts, c, True, speaker_label=event.get("speaker_label"))
            else:
                self._emit_state("interviewer_partial", partial_text=text, timestamp_ms=ts)
            return
        # Classify final utterances; partials only when long enough and at most once per interval.
        now = time.monotonic()
        if not final and (now - self._last_classify_time < self.update_interval or text == self._last_classified_partial
                          or len(text.split()) < self.min_partial_words):
            self._emit_state("interviewer_partial", partial_text=text, timestamp_ms=ts)
            return
        self._last_classify_time = now; self._last_classified_partial = text
        if final and looks_like_question(text) and self._question_state != "pending":
            # No partial-question draft is running for this sentence: start the answer now, in parallel
            # with the classification below.
            with self._lock: self._hint_qid = uuid.uuid4().hex[:12]; self._hints += 1
            self._emit("question_hint", question_id=self._hint_qid, text=text, timestamp_ms=ts,
                       classification={"speech_type": "new_question", "round_type": self._round, "source": "question_words"})
        screen = self.screen_provider() if self.screen_provider else None
        if screen and screen.get("problem_statement"):
            self._remember_problem({"problem_statement": screen["problem_statement"]}, ts)
        context = self._build_context(screen, text)
        try:
            # The screen reaches the classifier as text (screen understanding runs separately), never as an image.
            classification = self.classifier.classify(text, context, None)
            classification = self._normalize(classification)
            metrics = getattr(self.classifier, "last_metrics", None)
            if isinstance(metrics, dict): self.log.log("ai_call", **metrics, final=final)
        except Exception as exc:
            self._emit("listener_ai_error", text=text, timestamp_ms=ts, error=str(exc))
            # Do not silently substitute homemade keyword rules. A final utterance is kept and
            # re-classified when the connection returns, so the question is not lost.
            if final: self._queue_final_retry(event)
            self._emit_state("listener_classification_unavailable", partial_text=text, error=str(exc))
            self._drop_unused_hint("classification_failed")
            return
        if final:
            with self._lock: self._pending_final = None
        self._last_classification = classification
        self._remember_problem(classification, ts)
        confidence = event.get("confidence") if final else None
        self._apply_classification(text, ts, classification, final, speaker_label=event.get("speaker_label"), confidence=confidence)
        self._drop_unused_hint("not_a_new_question")

    def _take_hint_qid(self):
        with self._lock: qid, self._hint_qid = self._hint_qid, None
        return qid

    def _drop_unused_hint(self, reason):
        qid = self._take_hint_qid()
        if qid: self._emit("question_hint_cancelled", question_id=qid, reason=reason)

    def _queue_final_retry(self, event):
        retries = int(event.get("_retries", 0)) + 1
        with self._lock:
            if retries > self.max_final_retries:
                self._pending_final = None
                self._emit("listener_final_dropped", text=event.get("text", ""), retries=retries - 1)
                return
            self._pending_final = {**event, "_retries": retries}
            self._pending_retry_at = time.monotonic() + self.final_retry_seconds * retries
        self._emit("listener_reconnecting", text=event.get("text", ""), retry=retries)

    def _remember_problem(self, c, ts):
        problem = (c.get("problem_statement") or "").strip()
        if not problem: return
        with self._lock:
            if problem == self._saved_problem: return
            self._saved_problem = problem
            self._problem_history.append({"text": problem, "timestamp_ms": ts, "question_id": self._current_qid})
        self._emit("screen_problem_saved", text=problem, timestamp_ms=ts)

    def is_echo(self, text):
        if not self.echo_filter or len(_words(text)) < ECHO_MIN_WORDS: return False
        now = self.log.now_ms()
        with self._lock: heard = [t for ms, t in self._heard_interviewer if now - ms <= ECHO_WINDOW_MS]
        return any(echo_overlap(text, t) >= ECHO_MATCH for t in heard)

    def _process_candidate(self, event):
        text=(event.get("text") or "").strip()
        if not text: return
        if self.is_echo(text):
            # The microphone picked up the interviewer from the speakers: not the candidate speaking.
            if event.get("is_final"):
                with self._lock: self._echo_dropped += 1
                self._emit("candidate_echo_dropped", text=text, timestamp_ms=self.log.now_ms())
            return
        ts=int(event.get("timestamp_ms", self.log.now_ms())); final=bool(event.get("is_final"))
        with self._lock:
            self._candidate_speaking=not final; self._last_candidate=text; self._last_candidate_ms=ts
            self._candidate_last_activity_wall=time.monotonic()
            if self._question_state == "active" and self._current_qid:
                self._candidate_has_responded=True
            if final:
                self._candidate_speaking=False; self._candidate_history.append({"text":text,"timestamp_ms":ts})
                self.memory.add("candidate", text, ts, question_id=self._current_qid)
                self._emit("candidate_turn", text=text, timestamp_ms=ts, is_final=True, question_id=self._current_qid)
            else:
                self._emit("candidate_partial", text=text, timestamp_ms=ts, is_final=False, question_id=self._current_qid)

    def _normalize(self, c):
        c = dict(c or {})
        speech = c.get("speech_type", "statement")
        if speech not in VALID_SPEECH_TYPES: speech = "statement"
        round_type = c.get("round_type", self._round)
        difficulty = c.get("difficulty", "medium")
        topic_source = c.get("topic_source", "general_concept")
        language = c.get("language", "english")
        return {"speech_type": speech, "round_type": round_type, "difficulty": difficulty,
                "topic_source": topic_source, "language": language,
                "confidence": c.get("confidence", "unknown"), "reason": c.get("reason", "llm"),
                "referenced_question": c.get("referenced_question", ""),
                "project_name": c.get("project_name", ""), "screen_context": c.get("screen_context", ""),
                "problem_statement": c.get("problem_statement", "") or "",
                "matched_candidate_id": c.get("matched_candidate_id", "") or "",
                "match_confidence": c.get("match_confidence", "none") or "none",
                "suggested_actions": [a for a in (c.get("suggested_actions") or []) if isinstance(a, str)][:3],
                "source": c.get("source", "llm")}

    def _apply_classification(self, text, ts, c, final, speaker_label=None, confidence=None):
        st = c["speech_type"]
        with self._lock:
            if c.get("round_type") and c["round_type"] != "unknown": self._round = c["round_type"]
            if st in ("new_question", "sub_question", "follow_up"):
                if st == "new_question" and self._current_qid and self._question_state in ("pending", "active") and text != self._current_question:
                    same_utterance = bool(self._current_question and (text.startswith(self._current_question) or self._current_question.startswith(text)))
                    if not same_utterance: self._cancel_current("new_question_replaced", ts, text)
                if not self._current_qid:
                    # Reuse the speed-hint id so the answer already being drafted for it is kept.
                    self._current_qid = self._take_hint_qid() or uuid.uuid4().hex[:12]; self._question_state = "pending"; self._candidate_has_responded=False; self._candidate_stuck_emitted=False
                    self._not_started_emitted = False; self._question_ready_wall = None; self._question_confidence = None
                self._current_question = text
                if final:
                    self._question_state = "pending"; self._question_confidence = confidence
                    if st != "sub_question": self._candidate_has_responded = False; self._not_started_emitted = False
                extra = {"stt_confidence": confidence} if final and confidence is not None else {}
                self._emit("question_partial" if not final else "question_committed", question_id=self._current_qid,
                           text=text, timestamp_ms=ts, classification=c, candidate_interrupted=self._candidate_speaking, **extra)
                if final and self._candidate_speaking:
                    self._emit("interviewer_interruption", question_id=self._current_qid, text=text,
                               timestamp_ms=ts, interrupted_candidate_text=self._last_candidate)
            elif final:
                event_name = {"instruction":"interviewer_instruction", "small_talk":"interviewer_small_talk"}.get(st, "interviewer_statement")
                self._emit(event_name, text=text, timestamp_ms=ts, classification=c)
            if final:
                self._recent_interviewer.append(text)
                self._discussion.append({"speaker": speaker_label or "interviewer", "text": text, "timestamp_ms": ts})
                self.memory.add("interviewer", text, ts, speaker_label=speaker_label, question_id=self._current_qid)
            self._emit_state("interviewer_partial" if not final else "interviewer_final", last_text=text, classification=c)

    def _cancel_current(self, reason, ts, replacement):
        qid = self._current_qid
        self._emit("question_cancelled", question_id=qid, reason=reason, timestamp_ms=ts, replacement_text=replacement)
        self._question_state = "cancelled"; self._emit_state("question_cancelled")
        self._current_qid = None; self._current_question = ""

    def _build_context(self, screen=None, text=""):
        """Small, fast context: recent turns + summary instead of the whole transcript."""
        context = {**self._context, "current_question_text": self._current_question,
                   "recent_turns": self.memory.recent(CONTEXT_TURNS), "candidate_last_said": self._last_candidate,
                   "round_type": self._round, "speaker_state": "candidate" if self._candidate_speaking else "interviewer",
                   "screen_metadata": (screen or {}).get("window"),
                   "screen_description": (screen or {}).get("screen_context", ""),
                   "saved_problem": self._saved_problem,
                   "conversation_summary": self.memory.summary()[-1500:],
                   "discussion_points": list(self._discussion)[-12:] if self._round == "group_discussion" else [],
                   "last_screen_description": self._last_classification.get("screen_context", "") if self._last_classification else ""}
        if self.candidate_provider and text and len(text.split()) >= 3:
            try: context["candidate_matches"] = list(self.candidate_provider(text))[:5]
            except Exception: context["candidate_matches"] = []
        return context

    def _heartbeat(self):
        now = time.monotonic()
        if now - self._last_state_heartbeat >= 1.0:
            self._last_state_heartbeat = now
            with self._lock: self._emit_state("listener_tick", timestamp_ms=self.log.now_ms())
        with self._lock:
            if self._last_interviewer_activity_ms is not None and self._question_state == "pending":
                elapsed = self.log.now_ms() - self._last_interviewer_activity_ms
                # Wait for a real pause; a stuck "speaking" flag cannot block the answer for long.
                if elapsed >= self.silence_ms and (not self._interviewer_speaking or elapsed >= self.silence_ms + 2500):
                    self._question_state = "active"; self._question_ready_wall = time.monotonic()
                    extra = {"stt_confidence": self._question_confidence} if self._question_confidence is not None else {}
                    self._emit("question_ready", question_id=self._current_qid, text=self._current_question,
                               timestamp_ms=self.log.now_ms(), silence_ms=elapsed, **extra)
                    self._emit_state("question_ready")
            if (self._question_state == "active" and self._candidate_has_responded and
                    self._candidate_last_activity_wall is not None and not self._candidate_stuck_emitted and
                    time.monotonic()-self._candidate_last_activity_wall >= self.stuck_pause_ms/1000):
                self._candidate_stuck_emitted=True
                self._emit("candidate_stuck", question_id=self._current_qid, text=self._last_candidate,
                           timestamp_ms=self.log.now_ms(), pause_ms=int((time.monotonic()-self._candidate_last_activity_wall)*1000))
        self._check_not_started()
        self._check_pending_final()

    def _check_not_started(self):
        """Long silence after a question, before the candidate starts: Coach shows the first point."""
        with self._lock:
            if (self._question_state != "active" or self._candidate_has_responded or self._not_started_emitted
                    or self._question_ready_wall is None or self._candidate_speaking): return
            waited = time.monotonic() - self._question_ready_wall
            interviewer_quiet = self._last_interviewer_activity_ms is None or self.log.now_ms() - self._last_interviewer_activity_ms >= self.no_start_ms
            if waited * 1000 >= self.no_start_ms - self.silence_ms and interviewer_quiet:
                self._not_started_emitted = True
                self._emit("candidate_not_started", question_id=self._current_qid, text=self._current_question,
                           timestamp_ms=self.log.now_ms(), silence_ms=int(waited * 1000) + self.silence_ms)

    def _check_pending_final(self):
        with self._lock:
            if not self._pending_final or time.monotonic() < self._pending_retry_at: return
            event, self._pending_final = self._pending_final, None
        self._q.put(event)

    def mark_question_done(self, question_id=None, reason="answer_completed"):
        with self._lock:
            if not self._current_qid or (question_id and question_id != self._current_qid): return False
            qid = self._current_qid; self._question_state = "completed"
            self._emit("question_completed", question_id=qid, reason=reason, timestamp_ms=self.log.now_ms()); self._emit_state("question_completed")
            return True

    def snapshot(self):
        with self._lock:
            speaker_now = "silence"
            if self._candidate_speaking or (self._last_candidate_ms is not None and self.log.now_ms()-self._last_candidate_ms < 1500): speaker_now = "candidate"
            elif self._interviewer_speaking or (self._last_interviewer_activity_ms is not None and self.log.now_ms()-self._last_interviewer_activity_ms < 1500): speaker_now = "interviewer"
            return {"speaker": speaker_now,
                    "speech_type": self._last_classification.get("speech_type") if self._last_classification else "unknown",
                    "round_type": self._round, "difficulty": self._last_classification.get("difficulty") if self._last_classification else "unknown",
                    "topic_source": self._last_classification.get("topic_source") if self._last_classification else "unknown",
                    "language": self._last_classification.get("language") if self._last_classification else "unknown",
                    "current_question_id": self._current_qid, "current_question": self._current_question,
                    "question_state": self._question_state, "candidate_last_said": self._last_candidate,
                    "candidate_history": list(self._candidate_history), "recent_interviewer": list(self._recent_interviewer),
                    "project_name": self._last_classification.get("project_name", "") if self._last_classification else "",
                    "screen_context": self._last_classification.get("screen_context", "") if self._last_classification else "",
                    "saved_problem": self._saved_problem, "problem_history": list(self._problem_history),
                    "conversation_summary": self.memory.summary(), "recent_turns": self.memory.recent(),
                    "discussion_points": list(self._discussion)[-15:] if self._round == "group_discussion" else [],
                    "skipped_acknowledgements": self._skipped_acks, "echo_dropped": self._echo_dropped, "question_hints": self._hints}

    def _emit_state(self, reason, **extra):
        self._emit("listener_state", reason=reason, state=self.snapshot(), **extra)

    def _emit(self, event, **data):
        item = {"event": event, **data}; self.log.log("listener_event", **item)
        if self.callback:
            try: self.callback(item)
            except Exception: pass
