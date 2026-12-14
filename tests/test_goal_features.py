"""Tests for the goal-document gaps (items 1-14). Each test names the scenario it covers."""
import asyncio, gzip, io, json, os, sys, tempfile, threading, time, types, unittest, urllib.error
from unittest.mock import patch


class FakeLog:
    def __init__(self): self.t0 = time.monotonic(); self.events = []
    def now_ms(self): return int((time.monotonic() - self.t0) * 1000)
    def log(self, kind, **data): self.events.append((kind, data))


class ScriptedClassifier:
    def __init__(self, mapping, default='new_question', fail=False):
        self.mapping = mapping; self.default = default; self.fail = fail; self.calls = []
    def classify(self, text, context=None, screen=None):
        self.calls.append((text, context))
        if self.fail: raise RuntimeError('offline')
        value = self.mapping.get(text, self.default)
        return value if isinstance(value, dict) else {'speech_type': value, 'round_type': 'technical'}


def listener(classifier, **kw):
    from listener.agent import ListenerAgent
    events = []
    agent = ListenerAgent(FakeLog(), classifier=classifier, callback=events.append, **kw)
    return agent, events


def names(events): return [e['event'] for e in events]


# ---------------- Item 1 + 8: panel layout and temporary cards ----------------
class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try:
            from PyQt6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - PyQt6 not installed
            raise unittest.SkipTest(f'PyQt6 unavailable: {exc}')
        cls.app = QApplication.instance() or QApplication([])

    def panel(self, width):
        from panel.window import PracticePanel
        p = PracticePanel('T-1'); p.resize(width, 500); p.show(); self.app.processEvents(); return p

    def test_small_panel_shows_coach_card_instead_of_answer(self):
        p = self.panel(380)
        p.set_answer('One\nTwo\nThree\nFour\nFive')
        self.assertTrue(p.answer_card.isVisible()); self.assertFalse(p.coach_card.isVisible())
        p.set_coach({'show': True, 'request_type': 'stuck', 'text': 'Explain the API call next.'})
        self.app.processEvents()
        self.assertTrue(p.coach_card.isVisible()); self.assertFalse(p.answer_card.isVisible())
        self.assertEqual(p.coach_title.text(), 'NEXT POINT')
        p.collapse_coach(); self.app.processEvents()
        self.assertTrue(p.answer_card.isVisible()); self.assertFalse(p.coach_card.isVisible())

    def test_small_panel_limits_answer_to_next_three_lines(self):
        p = self.panel(380)
        p.set_answer('alpha one\nbeta two\ngamma three\ndelta four\nepsilon five')
        p.set_candidate('alpha one')
        import time; time.sleep(0.06); self.app.processEvents()   # redraws are batched (RENDER_MS)
        text = p.answer.toPlainText()
        self.assertNotIn('alpha', text); self.assertIn('beta', text); self.assertIn('delta', text); self.assertNotIn('epsilon', text)

    def test_large_panel_side_by_side_and_coding_card_survives_small_talk_collapse(self):
        from PyQt6.QtWidgets import QBoxLayout
        p = self.panel(900)
        self.assertEqual(p.cards_layout.direction(), QBoxLayout.Direction.LeftToRight)
        p.set_coach({'show': True, 'request_type': 'coding', 'text': 'Use two pointers', 'code': 'x=1'})
        p.collapse_coach(); self.app.processEvents()
        self.assertTrue(p.coach_card.isVisible())       # coding help is not temporary
        p.collapse_coach(force=True); self.app.processEvents()
        self.assertFalse(p.coach_card.isVisible())

    def test_typing_hint_is_a_next_line_not_a_card(self):
        p = self.panel(600)
        p.set_coach({'show': True, 'request_type': 'typing_hint', 'typing_hint': 'Run the code'})
        self.assertFalse(p.coach_card.isVisible()); self.assertEqual(p.hint_label.text(), 'NEXT: Run the code')

    def test_code_view_jumps_to_target_line_and_returns_to_cursor(self):
        p = self.panel(800)
        all_lines = [f'line {i}' for i in range(1, 41)]
        p.set_live_code({'text': '\n'.join(all_lines[7:18]), 'line_start': 8, 'cursor_line': 10, 'all_lines': all_lines})
        p.set_coach({'show': True, 'request_type': 'sub_question', 'text': 'It loops twice', 'target_line': 30})
        self.assertIn('30: line 30', p.live_code.toPlainText()); self.assertIn('28: line 28', p.live_code.toPlainText())
        p.collapse_coach()
        self.assertIn('10: line 10', p.live_code.toPlainText()); self.assertNotIn('30: line 30', p.live_code.toPlainText())


class CardLifecycleTests(unittest.TestCase):
    def test_sub_question_card_collapses_when_interview_moves_on(self):
        from coach.lifecycle import TemporaryCardTracker
        fired = []
        t = TemporaryCardTracker(lambda: fired.append(1))
        t.on_coach_shown({'request_type': 'sub_question', 'show': True})
        t.on_listener_event({'event': 'interviewer_small_talk'})            # student has not answered yet
        self.assertEqual(fired, [])
        t.on_listener_event({'event': 'candidate_turn', 'text': 'we used a queue'})
        t.on_listener_event({'event': 'interviewer_small_talk'})            # "Okay, nice" -> moved on
        self.assertEqual(fired, [1])

    def test_coding_card_is_not_temporary_and_new_question_collapses(self):
        from coach.lifecycle import TemporaryCardTracker
        fired = []
        t = TemporaryCardTracker(lambda: fired.append(1))
        t.on_coach_shown({'request_type': 'coding'})
        t.on_listener_event({'event': 'candidate_turn'}); t.on_listener_event({'event': 'interviewer_statement'})
        self.assertEqual(fired, [])
        t.on_coach_shown({'request_type': 'not_started'})
        t.on_listener_event({'event': 'question_committed', 'classification': {'speech_type': 'new_question'}})
        self.assertEqual(fired, [1])


# ---------------- Item 3: typing stall hints ----------------
class TypingWatcherTests(unittest.TestCase):
    def test_hint_after_stall_once_until_typing_again(self):
        from coach.typing import TypingStallWatcher
        now = [100.0]; hints = []
        w = TypingStallWatcher(hints.append, lambda: True, stall_seconds=2.5, cooldown_seconds=0, clock=lambda: now[0])
        w.on_editor_context({'method': 'uia', 'text': 'def f(:'})        # first snapshot is not typing
        now[0] += 5; self.assertFalse(w.check())
        w.on_editor_context({'method': 'uia', 'text': 'def f(x'})
        now[0] += 1; self.assertFalse(w.check())                            # still within stall window
        now[0] += 2; self.assertTrue(w.check()); self.assertEqual(len(hints), 1)
        now[0] += 10; self.assertFalse(w.check())                           # no new typing -> no new hint
        w.on_editor_context({'method': 'uia', 'text': 'def f(x):'}); now[0] += 3
        self.assertTrue(w.check())

    def test_no_hint_outside_coding_and_cooldown(self):
        from coach.typing import TypingStallWatcher
        now = [0.0]; hints = []; coding = [False]
        w = TypingStallWatcher(hints.append, lambda: coding[0], stall_seconds=1, cooldown_seconds=15, clock=lambda: now[0])
        w.on_editor_context({'method': 'uia', 'text': 'a'}); w.on_editor_context({'method': 'uia', 'text': 'ab'})
        now[0] += 2; self.assertFalse(w.check())
        coding[0] = True; self.assertTrue(w.check())
        w.on_editor_context({'method': 'uia', 'text': 'abc'}); now[0] += 2
        self.assertFalse(w.check())                                         # cooldown
        now[0] += 15; self.assertTrue(w.check())


# ---------------- Items 4, 5, 6, 7, 9, 10: Listener ----------------
class ListenerGoalTests(unittest.TestCase):
    def ev(self, agent, speaker, text, final=True, **extra):
        agent.process_now({'speaker': speaker, 'text': text, 'is_final': final, 'timestamp_ms': agent.log.now_ms(), **extra})

    def test_candidate_not_started_after_long_silence(self):
        agent, events = listener(ScriptedClassifier({}), silence_ms=10, no_start_ms=60)
        self.ev(agent, 'interviewer', 'What is a REST API?')
        time.sleep(0.03); agent._heartbeat()
        self.assertIn('question_ready', names(events)); self.assertNotIn('candidate_not_started', names(events))
        time.sleep(0.06); agent._heartbeat(); agent._heartbeat()
        self.assertEqual(names(events).count('candidate_not_started'), 1)

    def test_no_not_started_when_candidate_answers(self):
        agent, events = listener(ScriptedClassifier({}), silence_ms=10, no_start_ms=60)
        self.ev(agent, 'interviewer', 'What is a REST API?')
        time.sleep(0.03); agent._heartbeat()
        self.ev(agent, 'candidate', 'REST is', final=False)
        time.sleep(0.08); agent._heartbeat()
        self.assertNotIn('candidate_not_started', names(events))

    def test_stt_confidence_travels_with_question(self):
        agent, events = listener(ScriptedClassifier({}), silence_ms=10)
        self.ev(agent, 'interviewer', 'ye wala kaise kaam karta', confidence=0.41)
        committed = [e for e in events if e['event'] == 'question_committed'][0]
        self.assertEqual(committed['stt_confidence'], 0.41)
        time.sleep(0.03); agent._heartbeat()
        ready = [e for e in events if e['event'] == 'question_ready'][0]
        self.assertEqual(ready['stt_confidence'], 0.41)

    def test_group_discussion_points_by_speaker(self):
        cl = ScriptedClassifier({}, default={'speech_type': 'statement', 'round_type': 'group_discussion'})
        agent, events = listener(cl)
        self.ev(agent, 'interviewer', 'Remote work improves productivity', speaker_label='speaker_0')
        self.ev(agent, 'interviewer', 'But collaboration suffers', speaker_label='speaker_1')
        points = agent.snapshot()['discussion_points']
        self.assertEqual([p['speaker'] for p in points], ['speaker_0', 'speaker_1'])
        self.assertEqual(len(cl.calls[-1][1]['discussion_points']), 1)   # context sent to classifier

    def test_final_question_retried_after_network_drop(self):
        cl = ScriptedClassifier({}, fail=True)
        agent, events = listener(cl, final_retry_seconds=0.01)
        self.ev(agent, 'interviewer', 'Explain indexing')
        self.assertIn('listener_reconnecting', names(events))
        cl.fail = False; time.sleep(0.03); agent._heartbeat()
        queued = agent._q.get_nowait(); self.assertEqual(queued['text'], 'Explain indexing')
        agent._process(queued)
        self.assertIn('question_committed', names(events)); self.assertIsNone(agent._pending_final)

    def test_final_dropped_after_max_retries(self):
        agent, events = listener(ScriptedClassifier({}, fail=True), final_retry_seconds=0.0, max_final_retries=2)
        self.ev(agent, 'interviewer', 'Explain indexing')
        for _ in range(3):
            agent._heartbeat()
            try: agent._process(agent._q.get_nowait())
            except Exception: pass
        self.assertIn('listener_final_dropped', names(events))

    def test_problem_statement_saved_on_first_sight_and_kept(self):
        cl = ScriptedClassifier({'Solve this': {'speech_type': 'new_question', 'round_type': 'practical', 'problem_statement': 'Reverse a linked list.'},
                                 'Okay go ahead': {'speech_type': 'instruction', 'round_type': 'practical', 'problem_statement': ''}})
        agent, events = listener(cl)
        self.ev(agent, 'interviewer', 'Solve this'); self.ev(agent, 'interviewer', 'Okay go ahead')
        self.assertEqual(agent.snapshot()['saved_problem'], 'Reverse a linked list.')
        self.assertEqual(names(events).count('screen_problem_saved'), 1)
        self.assertEqual(cl.calls[-1][1]['saved_problem'], 'Reverse a linked list.')

    def test_memory_records_turns_in_order(self):
        agent, _ = listener(ScriptedClassifier({}))
        self.ev(agent, 'interviewer', 'What is indexing?'); self.ev(agent, 'candidate', 'It is like a book index')
        turns = agent.snapshot()['recent_turns']
        self.assertEqual([t['speaker'] for t in turns], ['interviewer', 'candidate'])


class MemoryTests(unittest.TestCase):
    def test_older_turns_folded_into_summary(self):
        from listener.memory import ConversationMemory
        calls = []
        def summarizer(previous, turns): calls.append(len(turns)); return f'summary of {len(turns)} turns'
        m = ConversationMemory(summarizer=summarizer, recent_turns=4, fold_batch=3, background=False)
        for i in range(8): m.add('interviewer' if i % 2 == 0 else 'candidate', f'turn {i}')
        self.assertEqual(calls, [3]); self.assertEqual(m.summary(), 'summary of 3 turns')
        self.assertEqual([t['text'] for t in m.recent(10)], [f'turn {i}' for i in range(3, 8)])

    def test_offline_fallback_keeps_extractive_note(self):
        from listener.memory import ConversationMemory
        def broken(previous, turns): raise RuntimeError('offline')
        m = ConversationMemory(summarizer=broken, recent_turns=2, fold_batch=2, background=False)
        for i in range(5): m.add('interviewer', f'question {i}')
        self.assertIn('question 0', m.summary()); self.assertIn('Earlier:', m.summary())


# ---------------- Items 5, 6: STT ----------------
class TranscriptTests(unittest.TestCase):
    def msg(self, text, final, speech_final, conf, speakers=()):
        words = [{'word': w, 'speaker': s} for w, s in zip(text.split(), speakers)] if speakers else []
        return json.dumps({'type': 'Results', 'is_final': final, 'speech_final': speech_final, 'start': 0.0,
                           'channel': {'alternatives': [{'transcript': text, 'confidence': conf, 'words': words}]}})

    def test_confidence_average_and_speaker_label(self):
        from stt.transcript import TranscriptProcessor
        out = []
        p = TranscriptProcessor('interviewer', FakeLog(), out.append)
        p.process_message(self.msg('remote work is', True, False, 0.9, speakers=(1, 1, 1)))
        p.process_message(self.msg('better', True, True, 0.5, speakers=(0,)))
        final = out[-1]
        self.assertTrue(final['is_final']); self.assertEqual(final['confidence'], 0.7); self.assertEqual(final['speaker_label'], 'speaker_1')
        p.process_message(self.msg('next', True, True, 0.8))
        self.assertNotIn('speaker_label', out[-1]); self.assertEqual(out[-1]['confidence'], 0.8)

    def test_diarize_only_on_interviewer_stream(self):
        from stt.deepgram_client import DeepgramConnection
        cfg = types.SimpleNamespace(model='nova-3', interim_results=True, punctuation=True, smart_format=True, endpointing_ms=300,
                                    language='multi', vocabulary=['Python'], proxy_url='', diarize=True)
        url = DeepgramConnection(cfg, types.SimpleNamespace(rate=16000, channels=1, speaker='interviewer'), None, None)._url()
        self.assertIn('diarize=true', url)
        url = DeepgramConnection(cfg, types.SimpleNamespace(rate=16000, channels=1, speaker='candidate'), None, None)._url()
        self.assertNotIn('diarize', url)


# ---------------- Item 6: answer shows "please repeat" on low confidence ----------------
class LowConfidenceAnswerTests(unittest.TestCase):
    def test_repeat_line_and_no_cache(self):
        from answer.client import AnswerAgent, REPEAT_LINE
        shown = []
        a = AnswerAgent(callback=lambda k, v: shown.append((k, v)))
        a._generate = lambda *args: None
        a.start_question({'question_id': 'q', 'text': 'ye wala kaise', 'classification': {'speech_type': 'new_question'}, 'stt_confidence': 0.3}, show=True, final=True)
        self.assertTrue(a._low_confidence)
        a._answer = 'It works like this.'; a._show(a._answer)
        self.assertTrue(shown[-1][1].startswith(REPEAT_LINE))
        a.start_question({'question_id': 'q2', 'text': 'What is SQL?', 'classification': {'speech_type': 'new_question'}, 'stt_confidence': 0.95}, show=True, final=True)
        self.assertFalse(a._low_confidence)


# ---------------- Item 7: retry helper ----------------
class RetryTests(unittest.TestCase):
    def test_retries_transient_then_succeeds(self):
        from answer.net import urlopen_retry
        calls = []; retries = []
        def fake(req, timeout=None):
            calls.append(1)
            if len(calls) < 3: raise urllib.error.URLError('down')
            return 'ok'
        with patch('urllib.request.urlopen', fake):
            self.assertEqual(urlopen_retry(lambda: 'req', 1, attempts=3, on_retry=lambda a, e: retries.append(a), sleep=lambda s: None), 'ok')
        self.assertEqual(retries, [1, 2])

    def test_client_error_not_retried(self):
        from answer.net import urlopen_retry
        calls = []
        def fake(req, timeout=None):
            calls.append(1); raise urllib.error.HTTPError('u', 401, 'no', {}, io.BytesIO(b''))
        with patch('urllib.request.urlopen', fake):
            with self.assertRaises(urllib.error.HTTPError): urlopen_retry(lambda: 'r', 1, attempts=3, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)


# ---------------- Item 11: Claude request rules ----------------
class ClaudeRequestTests(unittest.TestCase):
    def test_params_rules(self):
        from listener_server import claude
        params, beta = claude.build_params('claude-opus-5-5', 'SYS', [{'role': 'user', 'content': 'q'}], 4000, effort='low',
                                           json_schema={'type': 'object'}, profile='{"resume_facts":["x"]}', fast=True, thinking_off=True)
        self.assertNotIn('temperature', params); self.assertNotIn('tool_choice', params)
        self.assertNotIn('thinking', params)          # Opus 5.5 cannot disable thinking - never sent
        self.assertEqual(params['output_config'], {'effort': 'low', 'format': {'type': 'json_schema', 'schema': {'type': 'object'}}})
        self.assertEqual(params['system'][-1]['cache_control'], {'type': 'ephemeral', 'ttl': '1h'}); self.assertIn('resume_facts', params['system'][-1]['text'])
        self.assertEqual(params['speed'], 'fast'); self.assertEqual(params['fallbacks'], 'default'); self.assertTrue(beta)
        haiku, beta2 = claude.build_params('claude-haiku-5-5', 'SYS', [], 100, fast=True, thinking_off=True)
        self.assertNotIn('speed', haiku); self.assertNotIn('fallbacks', haiku); self.assertFalse(beta2)
        self.assertEqual(haiku['thinking'], {'type': 'disabled'})

    def test_profile_is_byte_stable(self):
        from listener_server import claude
        a = claude.profile_text({'resume_facts': ['a'], 'candidate_stack': ['Python'], 'conversation_history': [1]})
        b = claude.profile_text({'candidate_stack': ['Python'], 'resume_facts': ['a'], 'conversation_history': [2]})
        self.assertEqual(a, b)

    def test_fast_mode_429_retries_at_standard_speed_and_overload_switches_model(self):
        from listener_server import claude
        from tests.fakes import FakeClient, message, api_status_error
        replies = [api_status_error('RateLimitError', 429), message('ok')]
        fake = FakeClient(lambda params, stream: (lambda r: (_ for _ in ()).throw(r) if isinstance(r, Exception) else r)(replies.pop(0)))
        with patch.object(claude, 'get_client', return_value=fake):
            claude.complete('k', 'claude-opus-5-5', 'S', [{'role': 'user', 'content': 'q'}], fast=True, sleep=lambda s: None)
        self.assertEqual(fake.calls[0].get('speed'), 'fast'); self.assertNotIn('speed', fake.calls[1])
        replies = [api_status_error('APIStatusError', 529), api_status_error('APIStatusError', 529), message('ok')]
        fake = FakeClient(lambda params, stream: (lambda r: (_ for _ in ()).throw(r) if isinstance(r, Exception) else r)(replies.pop(0)))
        with patch.object(claude, 'get_client', return_value=fake):
            claude.complete('k', 'claude-opus-5-5', 'S', [{'role': 'user', 'content': 'q'}], sleep=lambda s: None)
        self.assertEqual([c['model'] for c in fake.calls], ['claude-opus-5-5', 'claude-opus-5-5', 'claude-sonnet-5-5'])

    def test_refusal_and_cutoff_detected(self):
        from listener_server import claude
        with self.assertRaises(claude.RefusalError): claude.text_of({'stop_reason': 'refusal', 'content': []})
        with self.assertRaises(claude.ClaudeError): claude.json_of({'stop_reason': 'max_tokens', 'content': [{'type': 'text', 'text': '{"a":'}]})
        self.assertEqual(claude.json_of({'content': [{'type': 'text', 'text': '{"a": 1}'}]}), {'a': 1})

    def test_coach_endpoint_routes_effort_and_parses_json(self):
        import listener_server.app as app_mod
        from fastapi.testclient import TestClient
        seen = []
        reply = {'model': 'claude-haiku-5-5', 'content': [{'type': 'text', 'text': json.dumps({'show': True, 'kind': 'typing_hint', 'text': '', 'return_to_main': '', 'code': '', 'language': 'none', 'tests': [], 'typing_hint': 'Run the code', 'approach': '', 'edge_cases': '', 'complexity': '', 'target_line': 0})}]}
        def fake(model, system, messages, **kw): seen.append((model, kw)); return dict(reply)
        with patch.object(app_mod, 'ANTHROPIC_API_KEY', 'k'), patch.object(app_mod, '_complete', fake):
            r = TestClient(app_mod.app).post('/coach', json={'type': 'typing_hint', 'context': {'resume_facts': ['x'], 'saved_problem': 'p'}})
        self.assertEqual(r.json()['typing_hint'], 'Run the code')
        model, kw = seen[0]
        self.assertEqual(model, app_mod.ANSWER_FAST_MODEL); self.assertEqual(kw['effort'], 'low'); self.assertTrue(kw['thinking_off'])
        self.assertIn('resume_facts', kw['profile']); self.assertEqual(kw['json_schema'], app_mod.COACH_SCHEMA)
        self.assertIn('problem_statement', app_mod.LISTENER_SCHEMA['required']); self.assertIn('matched_candidate_id', app_mod.LISTENER_SCHEMA['required'])

    def test_memory_endpoint(self):
        import listener_server.app as app_mod
        from fastapi.testclient import TestClient
        with patch.object(app_mod, 'ANTHROPIC_API_KEY', 'k'), patch.object(app_mod, '_complete', lambda *a, **k: {'content': [{'type': 'text', 'text': 'Asked about indexing.'}]}):
            r = TestClient(app_mod.app).post('/memory/summarize', json={'summary': '', 'turns': [{'speaker': 'interviewer', 'text': 'What is indexing?'}]})
        self.assertEqual(r.json()['summary'], 'Asked about indexing.')


# ---------------- Item 12: local log encryption ----------------
class LocalEncryptionTests(unittest.TestCase):
    def test_log_encrypted_and_upload_is_plain_gzip(self):
        from capture.session_log import SessionLog, read_session_log
        with tempfile.TemporaryDirectory() as d:
            log = SessionLog(d, 'ENC-TEST'); log.log('key', key='secret-typing'); log.close()
            raw = open(log.final_path, 'rb').read()
            self.assertTrue(log.final_path.endswith('.gz.enc')); self.assertNotIn(b'secret-typing', raw)
            events = read_session_log(log.final_path, d)
            self.assertIn('secret-typing', json.dumps(events))
            self.assertIn(b'secret-typing', gzip.decompress(log.upload_bytes()))

    def test_encryption_can_be_disabled(self):
        from capture.session_log import SessionLog
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {'LOCAL_LOG_ENCRYPTION': 'false'}):
            log = SessionLog(d, 'PLAIN'); log.close()
            self.assertTrue(log.final_path.endswith('events.jsonl.gz'))


# ---------------- Item 13: start window helpers and frozen runner ----------------
class PackagingTests(unittest.TestCase):
    def test_session_code_normalised(self):
        try:
            from panel.start_dialog import normalise_code, CODE_PATTERN
        except Exception as exc:
            self.skipTest(f'PyQt6 unavailable: {exc}')
        self.assertEqual(normalise_code(' abcd efgh '), 'ABCD-EFGH'); self.assertTrue(CODE_PATTERN.match('ABCD-EFGH'))
        self.assertFalse(CODE_PATTERN.match(normalise_code('abc')))

    def test_frozen_runner_never_relaunches_the_app(self):
        from code_testing import runner
        with patch.object(sys, 'frozen', True, create=True), patch('shutil.which', return_value=None), patch.dict(os.environ, {'PRACTICE_PYTHON': ''}):
            self.assertIsNone(runner.python_executable())
            result = runner.BackgroundCodeRunner().run('print(1)', 'python')
        self.assertFalse(result['supported'])
        with patch.dict(os.environ, {'PRACTICE_PYTHON': sys.executable}):
            self.assertTrue(runner.BackgroundCodeRunner().run('print(1)', 'python')['ok'])


# ---------------- Item 14: local faster-whisper ----------------
class WhisperLocalTests(unittest.TestCase):
    def setUp(self):
        try: import numpy  # noqa: F401
        except ImportError: self.skipTest('numpy unavailable')

    def test_utterances_cut_on_silence_and_fed_to_processor(self):
        import numpy as np
        from stt.whisper_local import WhisperLocalConnection
        from stt.transcript import TranscriptProcessor
        out = []; heard = []
        def transcriber(audio): heard.append(len(audio)); return 'what is indexing', 0.82
        cfg = types.SimpleNamespace(endpointing_ms=300, whisper_interim=False, queue_poll_seconds=0.01, whisper_model='small')
        inp = types.SimpleNamespace(rate=48000, channels=2, speaker='interviewer')
        conn = WhisperLocalConnection(cfg, inp, TranscriptProcessor('interviewer', FakeLog(), out.append), FakeLog(), transcriber=transcriber)
        def chunk(level):
            t = np.arange(4800) / 48000.0
            mono = (level * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
            return (np.repeat(mono, 2) * 32767).astype(np.int16).tobytes()
        async def run():
            ts = 0
            for level in [0.0005] * 5 + [0.3] * 10 + [0.0005] * 8:
                await conn.feed(ts, chunk(level)); ts += 100
            await conn.drain()
        asyncio.run(run())
        self.assertEqual(len(heard), 1)
        self.assertTrue(16000 * 1.0 <= heard[0] <= 16000 * 1.6)        # ~1 s of speech (+ trailing silence) at 16 kHz mono
        self.assertTrue(out[-1]['is_final']); self.assertEqual(out[-1]['text'], 'what is indexing'); self.assertEqual(out[-1]['confidence'], 0.82)

    def test_manager_selects_provider(self):
        from stt.stt_manager import STTManager
        from stt.whisper_local import WhisperLocalConnection
        cfg = types.SimpleNamespace(provider='whisper', whisper_model='small', whisper_device='cpu', whisper_compute_type='int8',
                                    language='multi', vocabulary=[], endpointing_ms=300, whisper_interim=False)
        stream = types.SimpleNamespace(live=None, speaker='candidate', rate=16000, channels=1)
        m = STTManager([stream], FakeLog(), cfg)
        self.assertIsInstance(m.connections[0], WhisperLocalConnection)


if __name__ == '__main__':
    unittest.main()
