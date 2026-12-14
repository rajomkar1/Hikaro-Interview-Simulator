"""Regression tests for the stability fixes (coach crash, payload size, screenshots,
preparation batching, empty first line, gzip limits, SQL parsing)."""
import gzip, io, json, os, tempfile, time, unittest
from unittest.mock import patch


class CoachCallTests(unittest.TestCase):
    def _agent(self, runner=None):
        from coach.agent import CoachAgent
        events = []
        agent = CoachAgent(callback=lambda k, v: events.append((k, v)), runner=runner)
        return agent, events

    def test_coach_result_shown_and_logged_without_crash(self):
        agent, events = self._agent()
        logged = []
        agent.log = type('L', (), {'log': lambda self, t, **d: logged.append(t)})()
        agent._call_sync = lambda p: {'show': True, 'text': 'Use a hash map', 'code': '', 'language': 'none'}
        agent._call({'type': 'sub_question', 'question_id': None, 'text': 'why?'})
        self.assertIn('coach', [k for k, _ in events])
        self.assertIn('coach_result', logged)
        self.assertNotIn('coach_error', [k for k, _ in events])

    def test_failed_code_is_repaired_and_panel_updated(self):
        from code_testing.runner import BackgroundCodeRunner
        agent, events = self._agent(runner=BackgroundCodeRunner(timeout=10))
        replies = [{'show': True, 'text': 'first', 'code': 'raise ValueError("x")', 'language': 'python'},
                   {'show': True, 'text': 'fixed', 'code': 'print("ok")', 'language': 'python'}]
        sent = []
        agent._call_sync = lambda p: (sent.append(p), replies.pop(0))[1]
        agent._call({'type': 'coding', 'question_id': None, 'text': 'q'})
        self.assertEqual(sent[1]['type'], 'code_repair')
        final = [v for k, v in events if k == 'coach'][-1]
        self.assertEqual(final['text'], 'fixed')
        self.assertTrue(final['test_result']['ok'])

    def test_stale_subquestion_hint_dropped(self):
        agent, events = self._agent()
        agent._qid = 'new'
        agent._call_sync = lambda p: {'show': True, 'text': 'old hint', 'code': '', 'language': 'none'}
        agent._call({'type': 'sub_question', 'question_id': 'old', 'text': 'x'})
        self.assertEqual([k for k, _ in events if k == 'coach'], [])


class PayloadTests(unittest.TestCase):
    def test_compact_context_drops_bank_and_paths(self):
        from answer.payload import compact_context
        ctx = {'prepared_questions': [1] * 100, 'repositories': [1], 'custom_vocab': ['x'], 'screen_file': 'C:/a.png',
               'resume_facts': ['f'], 'conversation_history': list(range(100))}
        out = compact_context(ctx)
        for k in ('prepared_questions', 'repositories', 'custom_vocab', 'screen_file'):
            self.assertNotIn(k, out)
        self.assertEqual(out['resume_facts'], ['f'])
        self.assertEqual(len(out['conversation_history']), 8)

    def test_screen_attachment_is_downscaled_jpeg(self):
        from PIL import Image
        from answer.payload import screen_attachment, MAX_EDGE
        import base64
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.png')
            Image.new('RGB', (3840, 2160), (20, 30, 40)).save(path)
            att = screen_attachment(path)
            self.assertEqual(att['mime_type'], 'image/jpeg')
            img = Image.open(io.BytesIO(base64.b64decode(att['base64'])))
            self.assertLessEqual(max(img.size), MAX_EDGE)
            self.assertIs(screen_attachment(path), att)  # cached
        self.assertIsNone(screen_attachment(None))

    def test_listener_sends_screenshot_only_when_screen_changes(self):
        from PIL import Image
        from listener.classifier import ListenerClassifier
        sent = []

        class R:
            def __enter__(s): return s
            def __exit__(s, *a): pass
            def read(s): return b'{"classification":{"speech_type":"small_talk"}}'

        def fake_open(req, timeout=None):
            sent.append(json.loads(req.data)['screen']); return R()

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'a.png'); Image.new('RGB', (100, 100)).save(path)
            c = ListenerClassifier(endpoint='http://x')
            with patch('urllib.request.urlopen', fake_open):
                c.classify('hi', {}, {'path': path})
                c.classify('hello', {}, {'path': path})
        self.assertIsNotNone(sent[0]); self.assertIsNone(sent[1])


class PrepBatchTests(unittest.TestCase):
    def test_questions_generated_in_batches_and_deduplicated(self):
        import prep.service as svc
        calls = []

        def fake(prompt, model=None, max_tokens=8000):
            calls.append(max_tokens)
            if 'Return JSON object with' in prompt:
                return {'profile': {'candidate_stack': ['Python']}, 'repositories': [], 'custom_vocab': ['Python', 'Python'], 'summary': 's'}
            cat = prompt.split('"category":"')[1].split('"')[0]
            return {'prepared_questions': [{'question': f'{cat} q{i}', 'answer': 'a'} for i in range(25)] + [{'question': 'Tell me about yourself', 'answer': 'a'}]}

        with patch.object(svc, '_anthropic_json', fake):
            result = svc.prepare_candidate('Dev', 'jd', 'resume', 'bg', [])
        self.assertEqual(len(calls), 1 + len(svc.QUESTION_BATCHES))
        self.assertEqual(result['prepared_question_count'], 101)  # 4x25 + one shared question kept once
        self.assertEqual(result['custom_vocab'], ['Python'])

    def test_one_failed_batch_does_not_fail_preparation(self):
        import prep.service as svc

        def fake(prompt, model=None, max_tokens=8000):
            if 'Return JSON object with' in prompt: return {'profile': {}, 'repositories': []}
            if '"category":"projects"' in prompt: raise svc.PrepError('boom')
            return {'prepared_questions': [{'question': prompt[-40:] + str(i), 'answer': 'a'} for i in range(5)]}

        with patch.object(svc, '_anthropic_json', fake):
            result = svc.prepare_candidate('Dev', '', '', '', [])
        self.assertGreater(result['prepared_question_count'], 0)
        self.assertEqual(result['supplement_error'][0]['category'], 'projects')

    def test_repo_budget_shared_fairly(self):
        from prep.service import _bounded_repo_material, REPO_CONTEXT_MAX
        repos = [{'name': f'r{i}', 'readme_and_source': [{'path': f'f{j}', 'content': 'x' * 12000} for j in range(20)]} for i in range(2)]
        out = _bounded_repo_material(repos)
        for r in out:
            total = sum(len(f['content']) for f in r['readme_and_source'])
            self.assertGreater(total, 30000); self.assertLessEqual(total, REPO_CONTEXT_MAX)

    def test_truncated_output_is_reported(self):
        import prep.service as svc
        from listener_server import claude
        from tests.fakes import FakeClient, message
        fake = FakeClient(lambda params, stream: message('{"a":', stop_reason='max_tokens'))
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'k'}), patch.object(claude, 'get_client', return_value=fake):
            with self.assertRaises(svc.PrepError) as ctx:
                svc._anthropic_json('x')
        self.assertIn('cut off', str(ctx.exception))
        self.assertNotIn('temperature', fake.calls[0])


class AnswerStreamServerTests(unittest.TestCase):
    def test_failed_draft_still_streams_full_answer(self):
        import listener_server.app as app_mod
        from listener_server import claude
        from fastapi.testclient import TestClient
        from tests.fakes import FakeClient, FakeStream, api_status_error
        def responder(params, stream):
            if params['model'] == app_mod.ANSWER_FAST_MODEL: raise api_status_error('BadRequestError', 400)
            return FakeStream(['Index is like a book index.'])
        fake = FakeClient(responder)
        with patch.object(app_mod, 'ANTHROPIC_API_KEY', 'k'), patch.object(claude, 'get_client', return_value=fake):
            r = TestClient(app_mod.app).post('/answer/stream', json={'question': 'What is an index?'})
        self.assertIn('Index is like a book index.', r.text)
        self.assertNotIn('"type": "error"', r.text); self.assertNotIn('"replace"', r.text)


class TrainerLogLimitTests(unittest.TestCase):
    def test_counts_lines_and_rejects_gzip_bomb(self):
        from fastapi import HTTPException
        import trainer.router as router
        self.assertEqual(router._count_gzip_lines(gzip.compress(b'{"a":1}\n{"b":2}\n{"c":3}')), 3)
        with patch.object(router, 'MAX_LOG_PLAIN', 1024 * 1024):
            with self.assertRaises(HTTPException) as ctx:
                router._count_gzip_lines(gzip.compress(b' ' * (5 * 1024 * 1024)))
        self.assertEqual(ctx.exception.status_code, 413)
        with self.assertRaises(ValueError):
            router._count_gzip_lines(gzip.compress(b'{"a":1}\n' * 1000)[:-30])


class RunnerSqlTests(unittest.TestCase):
    def test_semicolon_inside_string_literal(self):
        from code_testing.runner import BackgroundCodeRunner
        x = BackgroundCodeRunner().run("CREATE TABLE t(x TEXT); INSERT INTO t VALUES('a;b');", 'sql', [{'query': 'SELECT x FROM t'}])
        self.assertTrue(x['ok'], x); self.assertEqual(x['outputs'][0]['rows'], [('a;b',)])


if __name__ == '__main__':
    unittest.main()
