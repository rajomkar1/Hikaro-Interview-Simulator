"""End-to-end latency test: real server (FastAPI over HTTP) + real desktop Listener/Answer agents,
driven by the replay tool, with a fake Claude that has realistic delays. Verifies the speed rules with
the latency report (target: first word in under 2 s)."""
import json, os, re, socket, tempfile, threading, time, unittest
from unittest.mock import patch

from tests.fakes import FakeClient, FakeStream, message, json_message

SCRIPT = [
    {"speaker": "interviewer", "text": "Can you explain indexing in PostgreSQL?", "at_ms": 0, "duration_ms": 1800},
    {"speaker": "interviewer", "text": "Okay nice", "at_ms": 3600, "duration_ms": 500},
    {"speaker": "interviewer", "text": "Tell me about yourself", "at_ms": 5200, "duration_ms": 1200},
]
BANK = [{"question": "Please introduce yourself", "answer": "I am a Python developer who built a hotel booking app."}]


def fake_claude(classify_calls):
    def responder(params, stream):
        system = params['system'][0]['text']
        if params['max_tokens'] == 0: return message('')
        if system.startswith('You are Agent 1'):
            text = params['messages'][0]['content'][0]['text']
            utterance = text.split('CURRENT INTERVIEWER UTTERANCE:\n', 1)[1].split('\n\nCONTEXT JSON:', 1)[0]
            context = json.loads(text.split('CONTEXT JSON:\n', 1)[1])
            classify_calls.append(utterance)
            time.sleep(0.25)
            matches = context.get('candidate_matches') or []
            matched = matches[0]['id'] if ('yourself' in utterance and matches) else ''
            return json_message({"speech_type": "new_question", "round_type": "technical", "difficulty": "easy", "topic_source": "general_concept",
                                 "language": "english", "confidence": "high", "reason": "test", "project_name": "", "referenced_question": "",
                                 "screen_context": "", "problem_statement": "", "matched_candidate_id": matched,
                                 "match_confidence": "high" if matched else "none"})
        if system.startswith('You are Agent 2') and stream:
            if params['model'].startswith('claude-haiku'): return FakeStream(['Index is like a book index.'], model=params['model'], delay=0.05)
            return FakeStream(['Index is basically like a book index.\n', 'PostgreSQL jumps straight to the rows.'], model=params['model'], delay=0.15)
        if 'Predict 2-3 likely follow-up' in system: return json_message({'questions': ['What is a composite index?']})
        return message('A composite index covers several columns.')
    return responder


class PipelineLatencyTest(unittest.TestCase):
    def test_replay_meets_speed_rules(self):
        import uvicorn
        import listener_server.app as app_mod
        from listener_server import claude
        from tools.replay_session import run_replay
        from tools.latency_report import analyse, load_events
        classify_calls = []
        fake = FakeClient(fake_claude(classify_calls))
        sock = socket.socket(); sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]; sock.close()
        server = uvicorn.Server(uvicorn.Config(app_mod.app, host='127.0.0.1', port=port, log_level='warning'))
        with patch.object(app_mod, 'ANTHROPIC_API_KEY', 'k'), patch.object(claude, 'get_client', return_value=fake), \
                tempfile.TemporaryDirectory() as out:
            thread = threading.Thread(target=server.run, daemon=True); thread.start()
            for _ in range(100):
                if server.started: break
                time.sleep(0.05)
            try:
                path, _ = run_replay(SCRIPT, endpoint=f'http://127.0.0.1:{port}', context={'prepared_questions': BANK}, out=out, tail=2.5)
            finally:
                server.should_exit = True; thread.join(timeout=5)
            summary, rows = analyse(load_events(path, out))
        by_text = {r['text']: r for r in rows}
        live = by_text['Can you explain indexing in PostgreSQL?']; ready = by_text['Tell me about yourself']
        # The answer is never revealed before the interviewer has finished speaking (old bug 1).
        self.assertGreaterEqual(live['ready_after_end'], 600)
        # First answer word well under the plan's 2 s target, measured from the end of speech.
        self.assertLess(live['first_word_after_end'], 2000)
        self.assertEqual(live['source'], 'live')
        # A paraphrased prepared question is matched by the Listener's call and shown at the pause.
        self.assertEqual(ready['source'], 'prepared'); self.assertLess(ready['first_word_after_end'], 1500)
        # "Okay nice" is recorded but never sent to the AI.
        self.assertEqual(summary['acknowledgements_skipped'], 1); self.assertNotIn('Okay nice', classify_calls)
        # No restart churn: one full-answer stream for the one live question (draft + full in parallel).
        is_button = lambda c: 'CANDIDATE REQUEST' in json.dumps(c.get('messages'), ensure_ascii=False)
        full_streams = [c for c in fake.calls if c['stream'] and c['model'] == app_mod.ANSWER_MODEL and not is_button(c)]
        self.assertEqual(len(full_streams), 1)
        # Quick buttons: the top recommended button is pre-loaded once per answered question, never more.
        preloads = [c for c in fake.calls if c['stream'] and is_button(c)]
        self.assertLessEqual(len(preloads), 2)
        self.assertGreater(summary['ai_calls_by_kind'].get('answer_full', 0), 0)


if __name__ == '__main__':
    unittest.main()
