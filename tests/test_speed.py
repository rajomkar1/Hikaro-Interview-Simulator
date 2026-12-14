"""Unit tests for the real-time speed changes (pause detection, draft policy, screen reading and measurement)."""
import io, json, threading, time, types, unittest
from unittest.mock import patch


class Clock:
    def __init__(self): self.t = 0; self.events = []
    def now_ms(self): return self.t
    def log(self, type_, **data): self.events.append({'type': type_, **data})   # same signature as SessionLog.log


class Scripted:
    def __init__(self, speech='new_question', extra=None): self.calls = []; self.speech = speech; self.extra = extra or {}
    def classify(self, text, context=None, screen=None):
        self.calls.append({'text': text, 'context': context, 'screen': screen})
        return {'speech_type': self.speech, 'round_type': 'technical', 'difficulty': 'easy', **self.extra}


def make_listener(**kw):
    from listener.agent import ListenerAgent
    log = Clock(); events = []; cl = kw.pop('classifier', None) or Scripted()
    agent = ListenerAgent(log, classifier=cl, callback=events.append, silence_ms=700, update_interval=0, endpointing_ms=300, **kw)
    return agent, log, events, cl


def names(events): return [e['event'] for e in events]


# ---------------- pause measured from the end of speech ----------------
class PauseTimingTests(unittest.TestCase):
    def test_no_answer_reveal_while_interviewer_still_talking(self):
        agent, log, events, _ = make_listener()
        words = 'Can you explain how indexing works in PostgreSQL databases'.split()
        for i in range(3, len(words) + 1):            # partials keep arriving; Deepgram stamps the sentence START (0)
            log.t = i * 400
            agent.process_now({'speaker': 'interviewer', 'text': ' '.join(words[:i]), 'is_final': False, 'timestamp_ms': 0})
            agent._heartbeat()
        self.assertNotIn('question_ready', names(events))   # old code fired ~700 ms after the sentence started
        log.t = 4000
        agent.process_now({'speaker': 'interviewer', 'text': ' '.join(words) + '?', 'is_final': True, 'speech_final': True, 'timestamp_ms': 0})
        end = [e for e in events if e['event'] == 'interviewer_speech_end'][0]['timestamp_ms']
        self.assertEqual(end, 3700)                          # speech stopped endpointing_ms before speech_final
        log.t = 4300; agent._heartbeat(); self.assertNotIn('question_ready', names(events))
        log.t = 4400; agent._heartbeat(); self.assertIn('question_ready', names(events))   # end + 700 ms

    def test_speech_started_marker_holds_the_answer(self):
        agent, log, events, _ = make_listener()
        log.t = 1000
        agent.process_now({'speaker': 'interviewer', 'text': 'What is a primary key?', 'is_final': True, 'speech_final': True, 'timestamp_ms': 0})
        log.t = 1500; agent.process_now({'speaker': 'interviewer', 'event': 'speech_started', 'marker': True})
        log.t = 2300; agent._heartbeat(); self.assertNotIn('question_ready', names(events))   # interviewer resumed speaking
        agent.process_now({'speaker': 'interviewer', 'event': 'utterance_end', 'marker': True})
        log.t = 2300; agent._heartbeat(); self.assertIn('question_ready', names(events))


# ---------------- Listener: lightweight ----------------
class ListenerLightTests(unittest.TestCase):
    def test_short_partials_and_acknowledgements_not_classified(self):
        agent, log, events, cl = make_listener()
        agent.process_now({'speaker': 'interviewer', 'text': 'So tell', 'is_final': False, 'timestamp_ms': 0})
        agent.process_now({'speaker': 'interviewer', 'text': 'theek hai', 'is_final': True, 'timestamp_ms': 0})
        agent.process_now({'speaker': 'interviewer', 'text': 'Okay, why?', 'is_final': True, 'timestamp_ms': 0})
        self.assertEqual([c['text'] for c in cl.calls], ['Okay, why?'])           # questions are never skipped
        self.assertEqual(agent.snapshot()['skipped_acknowledgements'], 1)
        self.assertIn('theek hai', [t['text'] for t in agent.snapshot()['recent_turns']])  # still recorded

    def test_small_context_text_screen_and_candidates(self):
        screen = lambda: {'window': {'title': 'Zoom'}, 'screen_context': 'Two-sum problem on screen', 'problem_statement': 'Return indices of two numbers.'}
        agent, log, events, cl = make_listener(screen_provider=screen, candidate_provider=lambda text: [{'id': 'p0', 'question': 'Introduce yourself'}])
        for i in range(10): agent.memory.add('candidate', f'turn {i}')
        agent.process_now({'speaker': 'interviewer', 'text': 'Tell me about yourself', 'is_final': True, 'timestamp_ms': 0})
        call = cl.calls[-1]
        self.assertIsNone(call['screen'])                                            # never an image
        ctx = call['context']
        self.assertEqual(len(ctx['recent_turns']), 6); self.assertNotIn('candidate_history', ctx)
        self.assertEqual(ctx['screen_description'], 'Two-sum problem on screen')
        self.assertEqual(ctx['saved_problem'], 'Return indices of two numbers.')
        self.assertEqual(ctx['candidate_matches'][0]['id'], 'p0')


# ---------------- draft once, keep it ----------------
class DraftPolicyTests(unittest.TestCase):
    def agent(self):
        from answer.client import AnswerAgent
        a = AnswerAgent(log=Clock()); a.generated = []
        a._generate = lambda qid, q, cl, token, mode: a.generated.append(q)
        return a

    def ev(self, kind, text, qid='q1', speech='new_question', **extra):
        return {'event': kind, 'question_id': qid, 'text': text, 'classification': {'speech_type': speech, **extra.pop('cl', {})}, **extra}

    def test_partials_start_once_and_final_keeps_draft(self):
        a = self.agent()
        a.on_listener_event(self.ev('question_partial', 'Can you explain'))                 # 3 words: wait
        a.on_listener_event(self.ev('question_partial', 'Can you explain indexing'))        # start draft
        a.on_listener_event(self.ev('question_partial', 'Can you explain indexing in'))     # no restart
        a.on_listener_event(self.ev('question_partial', 'Can you explain indexing in Postgres'))
        time.sleep(0.05)
        self.assertEqual(a.generated, ['Can you explain indexing'])
        a.on_listener_event(self.ev('question_committed', 'Um, can you explain indexing in Postgres?'))
        time.sleep(0.05)
        self.assertEqual(len(a.generated), 2)          # final differs materially ("in Postgres") -> one restart
        a2 = self.agent()
        a2.on_listener_event(self.ev('question_partial', 'What is a primary key'))
        a2.on_listener_event(self.ev('question_committed', 'Okay so what is a primary key?'))
        time.sleep(0.05)
        self.assertEqual(a2.generated, ['What is a primary key'])                          # draft kept
        self.assertTrue(any(e['type'] == 'answer_draft_kept' for e in a2.log.events))

    def test_listener_match_shows_ready_answer_without_generation(self):
        a = self.agent(); shown = []; a.callback = lambda k, v: shown.append((k, v)) if k == 'answer' else None
        a.set_prepared_bank([{'question': 'Please introduce yourself', 'answer': 'I am a Python developer.'}])
        cands = a.match_candidates('Tell me about yourself')
        self.assertEqual(cands[0]['question'], 'Please introduce yourself')
        cl = {'matched_candidate_id': cands[0]['id'], 'match_confidence': 'high'}
        a.on_listener_event(self.ev('question_committed', 'Tell me about yourself', cl=cl))
        a.on_listener_event({'event': 'question_ready', 'question_id': 'q1', 'text': 'Tell me about yourself'})
        self.assertEqual(a.generated, []); self.assertEqual(shown[-1][1], 'I am a Python developer.')
        self.assertTrue(any(e['type'] == 'answer_first_visible' and e['source'] == 'prepared' for e in a.log.events))

    def test_medium_match_still_generates(self):
        a = self.agent(); a.set_prepared_bank([{'question': 'Please introduce yourself', 'answer': 'x'}])
        cid = a.match_candidates('Tell me about yourself')[0]['id']
        a.on_listener_event(self.ev('question_committed', 'Tell me about yourself', cl={'matched_candidate_id': cid, 'match_confidence': 'medium'}))
        time.sleep(0.05); self.assertEqual(a.generated, ['Tell me about yourself'])


class StreamProtocolTests(unittest.TestCase):
    def test_draft_then_replace_then_final(self):
        from answer.client import AnswerAgent
        lines = [b'data: {"type":"draft","text":"Draft line."}\n', b'data: {"type":"replace"}\n',
                 b'data: {"type":"text","text":"Final one.\\n"}\n', b'data: {"type":"text","text":"Final two."}\n',
                 b'data: {"type":"meta","stage":"full","model":"m","first_token_ms":300,"total_ms":900,"usage":{}}\n', b'data: [DONE]\n']
        class Resp:
            def __enter__(s): return s
            def __exit__(s, *a): pass
            def __iter__(s): return iter(lines)
        shown = []; log = Clock()
        a = AnswerAgent(callback=lambda k, v: shown.append(v) if k == 'answer' else None, log=log)
        with patch('urllib.request.urlopen', return_value=Resp()):
            a.start_question({'question_id': 'q', 'text': 'What is an index?', 'classification': {'speech_type': 'new_question'}}, show=True, final=True)
            a._worker.join(2)
        self.assertEqual(shown[0], 'Draft line.'); self.assertEqual(shown[-1], 'Final one.\nFinal two.')
        self.assertFalse(any('Draft line.' in x and 'Final' in x for x in shown))   # draft never glued to the final answer
        self.assertTrue(any(e['type'] == 'ai_call' and e['kind'] == 'answer_full' for e in log.events))


class PredictionGateTests(unittest.TestCase):
    def test_gate_turns_off_when_unused_and_respects_modes(self):
        from answer.client import PredictionGate
        g = PredictionGate(mode='auto', min_rounds=4, min_hit_rate=0.25)
        for _ in range(4): self.assertTrue(g.allowed()); g.record_round()
        self.assertFalse(g.allowed())          # 0 hits in 4 rounds
        g.record_hit(); self.assertTrue(g.allowed())
        self.assertFalse(PredictionGate(mode='off').allowed()); self.assertTrue(PredictionGate(mode='on').allowed())


class MatchingTests(unittest.TestCase):
    def test_same_question_and_candidates(self):
        from answer.matching import same_question, candidates
        self.assertTrue(same_question('Um so what is a primary key?', 'what is a primary key'))
        self.assertFalse(same_question('what is a primary key in SQL', 'what is a primary key'))   # new content word -> restart
        self.assertTrue(same_question('what is a primary key, please?', 'what is a primary key'))
        self.assertFalse(same_question('what is a foreign key', 'what is a primary key'))
        self.assertFalse(same_question('why did you use Redis for caching here', 'why did you use Redis'))
        found = candidates('How did you deploy the booking app?', [('p0', 'Tell me about yourself'), ('p1', 'How was the booking app deployed?'), ('p2', 'What is Docker?')])
        self.assertEqual(found[0]['id'], 'p1'); self.assertNotIn('p0', [f['id'] for f in found])


# ---------------- layered coding help ----------------
class CoachQuickTests(unittest.TestCase):
    def test_quick_approach_first_then_full(self):
        from coach.agent import CoachAgent
        shown = []
        c = CoachAgent(callback=lambda k, v: shown.append(v) if k == 'coach' else None)
        def fake(payload):
            if payload['type'] == 'quick_approach': return {'show': True, 'approach': 'Use a hash map.'}
            time.sleep(0.2); return {'show': True, 'text': 'Full answer', 'code': '', 'language': 'none'}
        c._call_sync = fake
        c.request('coding', 'Two sum').join(2); time.sleep(0.05)
        self.assertEqual(shown[0]['text'], 'Use a hash map.'); self.assertTrue(shown[0]['preview'])
        self.assertEqual(shown[-1]['text'], 'Full answer'); self.assertEqual(shown[-1]['request_type'], 'coding')

    def test_quick_suppressed_when_full_arrives_first(self):
        from coach.agent import CoachAgent
        shown = []
        c = CoachAgent(callback=lambda k, v: shown.append(v) if k == 'coach' else None)
        def fake(payload):
            if payload['type'] == 'quick_approach': time.sleep(0.2); return {'show': True, 'approach': 'late'}
            return {'show': True, 'text': 'Full answer', 'code': '', 'language': 'none'}
        c._call_sync = fake
        c.request('coding', 'Two sum'); time.sleep(0.4)
        self.assertEqual([s['text'] for s in shown], ['Full answer'])


# ---------------- independent screen understanding ----------------
class ScreenUnderstandingTests(unittest.TestCase):
    def test_settle_interval_window_change_and_panel_skip(self):
        from screen_context.understanding import ScreenUnderstanding
        now = [0.0]; snap = {'path': 'a.jpg', 'window': {'title': 'Zoom Meeting', 'process': 'zoom.exe'}}; calls = []
        def describer(att, window): calls.append(window['title']); return {'screen_context': 'Two-sum problem', 'problem_statement': 'Two sum', 'relevant': True}
        s = ScreenUnderstanding(lambda: dict(snap), describer=describer, clock=lambda: now[0], attachment=lambda p: {'base64': 'x'})
        self.assertFalse(s.tick())                     # first sight: wait for it to settle
        now[0] = 0.6; self.assertFalse(s.tick())        # settle is 1.0 s
        now[0] = 1.1; self.assertTrue(s.tick()); self.assertEqual(s.latest()['problem_statement'], 'Two sum')
        snap['path'] = 'b.jpg'; now[0] = 2.0; s.tick(); now[0] = 4.0
        self.assertFalse(s.tick())                     # same window, < 10 s since last description
        snap['path'] = 'c.jpg'; snap['window'] = {'title': 'solution.py - VS Code', 'process': 'code.exe'}
        now[0] = 4.1; s.tick(); now[0] = 5.7
        self.assertTrue(s.tick())                      # window changed -> describe at once
        snap['path'] = 'd.jpg'; snap['window'] = {'title': 'PRACTICE SESSION ABCD', 'process': 'python.exe'}
        now[0] = 30; s.tick(); now[0] = 32; self.assertFalse(s.tick())   # never the practice panel
        self.assertEqual(calls, ['Zoom Meeting', 'solution.py - VS Code'])


class CodeReaderGateTests(unittest.TestCase):
    def test_is_coding_window(self):
        from screen_context.code_reader import is_coding_window
        self.assertTrue(is_coding_window({'process': 'Code.exe', 'title': 'main.py'}))
        self.assertTrue(is_coding_window({'process': 'chrome.exe', 'title': 'Two Sum - LeetCode'}))
        self.assertFalse(is_coding_window({'process': 'chrome.exe', 'title': 'YouTube'}))
        self.assertFalse(is_coding_window({'process': 'zoom.exe', 'title': 'Zoom Meeting'}))
        self.assertFalse(is_coding_window({'process': 'python.exe', 'title': 'PRACTICE SESSION ABCD'}))


# ---------------- 13: latency report ----------------
class LatencyReportTests(unittest.TestCase):
    def test_measures_from_speech_end(self):
        from tools.latency_report import analyse
        events = [
            {'t': 1000, 'type': 'listener_event', 'event': 'question_partial', 'question_id': 'q', 'text': 'What is'},
            {'t': 2300, 'type': 'listener_event', 'event': 'interviewer_speech_end', 'timestamp_ms': 2000},
            {'t': 2500, 'type': 'listener_event', 'event': 'question_committed', 'question_id': 'q', 'text': 'What is SQL?', 'classification': {'speech_type': 'new_question'}},
            {'t': 2700, 'type': 'listener_event', 'event': 'question_ready', 'question_id': 'q', 'text': 'What is SQL?'},
            {'t': 2750, 'type': 'answer_first_visible', 'question_id': 'q', 'source': 'live', 'draft': True},
            {'t': 2800, 'type': 'ai_call', 'kind': 'answer_full', 'first_token_ms': 400, 'usage': {'input_tokens': 100, 'cache_read_input_tokens': 900}},
            {'t': 3000, 'type': 'listener_event', 'event': 'acknowledgement_skipped', 'text': 'okay'},
        ]
        summary, rows = analyse(events)
        self.assertEqual(rows[0]['commit_after_end'], 500); self.assertEqual(rows[0]['ready_after_end'], 700)
        self.assertEqual(rows[0]['first_word_after_end'], 750); self.assertTrue(summary['target_met_p90'])
        self.assertEqual(summary['prompt_cache_read_ratio'], 0.9); self.assertEqual(summary['acknowledgements_skipped'], 1)

    def test_replay_script_events_shape(self):
        from tools.replay_session import script_events
        evs = script_events([{'speaker': 'interviewer', 'text': 'What is an index please', 'at_ms': 0, 'duration_ms': 1000}])
        self.assertFalse(evs[0][1]['is_final']); self.assertTrue(evs[-1][1]['speech_final'])
        self.assertEqual(evs[-1][0], 1300); self.assertEqual(evs[-1][1]['text'], 'What is an index please')
        self.assertEqual([len(e['text'].split()) for _, e in evs[:-1]], sorted(len(e['text'].split()) for _, e in evs[:-1]))


if __name__ == '__main__':
    unittest.main()
