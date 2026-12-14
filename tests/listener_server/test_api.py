import unittest, json
from unittest.mock import patch
from fastapi.testclient import TestClient
from listener_server import app as module
from listener_server import claude
from tests.fakes import FakeClient, FakeStream, message, json_message

CLASSIFICATION = {"speech_type": "small_talk", "round_type": "HR", "difficulty": "easy", "topic_source": "general_concept", "language": "english",
                  "confidence": "high", "reason": "acknowledgement", "project_name": "", "referenced_question": "", "screen_context": "",
                  "problem_statement": "", "matched_candidate_id": "", "match_confidence": "none"}
COACH = {'show': True, 'kind': 'sub_question', 'text': 'Answer it briefly.', 'return_to_main': 'Then return to the main answer.', 'code': '',
         'language': 'none', 'tests': [], 'typing_hint': '', 'approach': '', 'edge_cases': '', 'complexity': '', 'target_line': 0}


def with_client(responder):
    fake = FakeClient(responder)
    return fake, patch.object(claude, 'get_client', return_value=fake)


class Tests(unittest.TestCase):
    def setUp(self): self.client = TestClient(module.app)

    def test_health(self):
        r = self.client.get('/health'); self.assertEqual(r.status_code, 200); self.assertIn('model', r.json())

    def test_classify_payload_and_parse(self):
        fake, p = with_client(lambda params, stream: json_message(CLASSIFICATION))
        with patch.object(module, 'ANTHROPIC_API_KEY', 'fake'), p:
            r = self.client.post('/listener/classify', json={'text': 'Okay, nice.', 'context': {'round_type': 'HR', 'resume_facts': ['x']}})
        self.assertEqual(r.status_code, 200); self.assertEqual(r.json()['classification']['speech_type'], 'small_talk')
        sent = fake.calls[0]
        self.assertEqual(sent['thinking'], {'type': 'disabled'})                     # Haiku: thinking off on the live path
        self.assertEqual(sent['output_config']['format']['type'], 'json_schema')
        self.assertNotIn('temperature', sent); self.assertNotIn('tool_choice', sent)
        self.assertEqual(sent['system'][-1]['cache_control'], {'type': 'ephemeral', 'ttl': '1h'})
        self.assertIn('resume_facts', sent['system'][-1]['text'])                    # profile cached, not in the user turn
        self.assertNotIn('resume_facts', sent['messages'][0]['content'][0]['text'])
        self.assertEqual(r.json()['metrics']['kind'], 'listener')

    def test_missing_server_key_returns_service_error(self):
        with patch.object(module, 'ANTHROPIC_API_KEY', ''):
            r = self.client.post('/listener/classify', json={'text': 'What is Python?', 'context': {}})
            self.assertEqual(r.status_code, 503)


class Step4Step5APITests(unittest.TestCase):
    def setUp(self): self.client = TestClient(module.app)

    def test_project_answer_guard_streams_warning_without_model_call(self):
        fake, p = with_client(lambda params, stream: self.fail('no model call expected'))
        with patch.object(module, 'ANTHROPIC_API_KEY', 'configured'), p:
            with self.client.stream('POST', '/answer/stream', json={'question_id': 'q1', 'question': 'What did you use in your project?', 'classification': {'topic_source': 'project'}, 'context': {}, 'mode': 'normal'}) as r:
                body = ''.join(r.iter_text())
        self.assertIn('Not in your project data', body); self.assertIn('[DONE]', body); self.assertEqual(fake.calls, [])

    def test_answer_requires_server_key(self):
        with patch.object(module, 'ANTHROPIC_API_KEY', ''):
            r = self.client.post('/answer/stream', json={'question': 'What is SQL?', 'classification': {}, 'context': {}, 'mode': 'normal'})
            self.assertEqual(r.status_code, 503)

    def test_coach_requires_server_key(self):
        with patch.object(module, 'ANTHROPIC_API_KEY', ''):
            r = self.client.post('/coach', json={'type': 'stuck', 'text': 'I think...', 'context': {}})
            self.assertEqual(r.status_code, 503)


def sse_packets(body):
    return [json.loads(line[5:]) for line in body.splitlines() if line.startswith('data:') and line.strip() != 'data: [DONE]']


class LiveAPITests(unittest.TestCase):
    def setUp(self): self.client = TestClient(module.app)

    def test_draft_and_full_answer_run_in_parallel_full_replaces_draft(self):
        def responder(params, stream):
            if params['model'] == module.ANSWER_FAST_MODEL:
                return FakeStream(['An index helps ', 'find rows faster.'], model=params['model'])
            return FakeStream(['Index is like a book index.\n', 'We added one on booking date.'], model=params['model'], delay=0.05)
        fake, p = with_client(responder)
        with patch.object(module, 'ANTHROPIC_API_KEY', 'fake'), p:
            with self.client.stream('POST', '/answer/stream', json={'question': 'What is indexing?', 'classification': {'difficulty': 'hard'}, 'context': {}, 'mode': 'normal'}) as r:
                packets = sse_packets(''.join(r.iter_text()))
        kinds = [x['type'] for x in packets]
        self.assertIn('draft', kinds); self.assertIn('replace', kinds)
        self.assertLess(kinds.index('draft'), kinds.index('replace')); self.assertLess(kinds.index('replace'), kinds.index('text'))
        self.assertEqual(''.join(x['text'] for x in packets if x['type'] == 'text'), 'Index is like a book index.\nWe added one on booking date.')
        self.assertEqual(len(fake.calls), 2)
        full = [c for c in fake.calls if c['model'] == module.ANSWER_MODEL][0]
        draft = [c for c in fake.calls if c['model'] == module.ANSWER_FAST_MODEL][0]
        self.assertEqual(full['output_config']['effort'], module.DIFFICULTY_EFFORT['hard'])   # adapts to live difficulty
        self.assertEqual(full['speed'], 'fast'); self.assertEqual(full['fallbacks'], 'default'); self.assertTrue(full['beta'])
        self.assertEqual(draft['thinking'], {'type': 'disabled'})
        self.assertNotIn('assistant', [m['role'] for m in full['messages']])               # no prefill / no dependency on the draft
        self.assertEqual({x.get('stage') for x in packets if x['type'] == 'meta'}, {'draft', 'full'})

    def test_coach_structured_response(self):
        fake, p = with_client(lambda params, stream: json_message(COACH))
        with patch.object(module, 'ANTHROPIC_API_KEY', 'fake'), p:
            r = self.client.post('/coach', json={'type': 'sub_question', 'text': 'Why did you use index?', 'main_question': 'Explain SQL optimization', 'context': {}})
        self.assertEqual(r.status_code, 200); self.assertTrue(r.json()['show']); self.assertEqual(r.json()['return_to_main'], 'Then return to the main answer.')
        self.assertEqual(fake.calls[0]['output_config']['effort'], 'low')

    def test_quick_approach_uses_fast_model(self):
        fake, p = with_client(lambda params, stream: json_message({**COACH, 'kind': 'quick_approach', 'approach': 'Use two pointers.'}))
        with patch.object(module, 'ANTHROPIC_API_KEY', 'fake'), p:
            r = self.client.post('/coach', json={'type': 'quick_approach', 'text': 'Reverse a list', 'context': {}})
        self.assertEqual(r.json()['approach'], 'Use two pointers.'); self.assertEqual(fake.calls[0]['model'], module.ANSWER_FAST_MODEL)


class PredictionAPITests(unittest.TestCase):
    def setUp(self): self.client = TestClient(module.app)

    def test_prediction_returns_questions(self):
        fake, p = with_client(lambda params, stream: json_message({'questions': ['What is an index?', 'How do you optimize a query?', 'What is a transaction?']}))
        with patch.object(module, 'ANTHROPIC_API_KEY', 'fake'), p:
            r = self.client.post('/answer/predict', json={'question': 'Explain SQL optimization', 'context': {}, 'classification': {}})
        self.assertEqual(r.status_code, 200); self.assertEqual(len(r.json()['questions']), 3)

    def test_prepared_answer(self):
        fake, p = with_client(lambda params, stream: message('An index helps a database find rows faster.'))
        with patch.object(module, 'ANTHROPIC_API_KEY', 'fake'), p:
            r = self.client.post('/answer/prepare', json={'question': 'What is an index?', 'context': {}, 'classification': {}})
        self.assertEqual(r.status_code, 200); self.assertIn('index', r.json()['answer'].lower())

    def test_warmup_uses_max_tokens_zero_and_matches_live_settings(self):
        fake, p = with_client(lambda params, stream: message(''))
        with patch.object(module, 'ANTHROPIC_API_KEY', 'fake'), p:
            r = self.client.post('/answer/warmup', json={'context': {'resume_facts': ['x']}})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(all(c['max_tokens'] == 0 and not c['stream'] and 'format' not in c.get('output_config', {}) for c in fake.calls))
        efforts = {c['output_config']['effort'] for c in fake.calls if c['model'] == module.ANSWER_MODEL}
        self.assertEqual(efforts, set(module.DIFFICULTY_EFFORT.values()))
        self.assertTrue(all(c.get('speed') == 'fast' for c in fake.calls if c['model'] == module.ANSWER_MODEL))


if __name__ == '__main__': unittest.main()
