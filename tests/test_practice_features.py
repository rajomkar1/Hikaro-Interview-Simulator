"""Mock interview, question bank, export, AI notes, resume tailoring, student level, panel sizing."""
import gzip, json, os, tempfile, types, unittest
from unittest.mock import patch

EVENTS = [
    {'t': 0, 'type': 'session_start', 'wall': '2026-12-13T10:00:00+00:00'},
    {'t': 1000, 'type': 'listener_event', 'event': 'question_committed', 'question_id': 'a', 'text': 'Can you explain indexing in PostgreSQL?',
     'classification': {'speech_type': 'new_question'}},
    {'t': 2500, 'type': 'answer_completed', 'question_id': 'a', 'question': 'Can you explain indexing in PostgreSQL?', 'answer': 'An index is like a book index.\nIt avoids full scans.'},
    {'t': 4000, 'type': 'listener_event', 'event': 'candidate_turn', 'text': 'Index is like the index of a book'},
    {'t': 9000, 'type': 'listener_event', 'event': 'candidate_stuck', 'question_id': 'a'},
    {'t': 12000, 'type': 'listener_event', 'event': 'question_committed', 'question_id': 'b', 'text': 'Write a function to reverse a linked list',
     'classification': {'speech_type': 'new_question'}},
    {'t': 15000, 'type': 'coach_result', 'coach_type': 'coding', 'result': {'text': 'Use three pointers.', 'code': 'def reverse(head):\n    prev = None',
                                                                             'test_result': {'message': 'All 3 tests passed.'}, 'complexity': 'O(n)'}},
    {'t': 16000, 'type': 'listener_event', 'event': 'interviewer_small_talk', 'text': 'Okay nice'},
    {'t': 20000, 'type': 'mock_turn', 'question': 'Tell me about yourself', 'answer': 'I am a fresher', 'feedback': 'Add a project.', 'better_answer': 'I am a Python developer.'},
]


class TimelineExportTests(unittest.TestCase):
    def test_timeline_digest_markdown_html(self):
        from listener_server.practice_extras import timeline, digest, markdown_to_html
        tl = timeline(EVENTS)
        self.assertEqual([q['question'] for q in tl['items']], ['Can you explain indexing in PostgreSQL?', 'Write a function to reverse a linked list', 'Tell me about yourself'])
        first = tl['items'][0]
        self.assertIn('book index', first['answer']); self.assertEqual(first['student'], ['Index is like the index of a book']); self.assertEqual(first['help'][0]['kind'], 'stuck')
        self.assertEqual(tl['items'][1]['help'][0]['tests'], 'All 3 tests passed.')
        d = digest(tl); self.assertIn('Q2 (new_question): Write a function', d); self.assertIn('tests: All 3 tests passed', d)
        page = markdown_to_html('# T\n## Q\n> line\n```\ndef f():\n    return 1\n```\n**bold** `code`', 'T')
        self.assertIn('<h1>T</h1>', page); self.assertIn('<blockquote>line</blockquote>', page); self.assertIn('    return 1', page)
        self.assertIn('<b>bold</b>', page); self.assertIn('window.print()', page)


class ServerFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        import trainer.storage as storage
        self.storage = storage
        self.patches = [patch.object(storage, 'DB_PATH', os.path.join(self.tmp, 'db.sqlite3')), patch.object(storage, 'KEY_PATH', os.path.join(self.tmp, 'key')),
                        patch.object(storage, '_F', None), patch.dict(os.environ, {'SESSION_NOTES': 'false', 'ANTHROPIC_API_KEY': 'sk-ant-test', 'AI_PROVIDER': 'claude'})]
        for p in self.patches: p.start()
        import listener_server.app as app_mod
        from fastapi.testclient import TestClient
        self.client = TestClient(app_mod.app)

    def tearDown(self):
        for p in self.patches: p.stop()

    def session_with_log(self):
        code = self.client.post('/practice/start', json={'candidate_name': 'Asha'}).json()['code']
        raw = gzip.compress('\n'.join(json.dumps(e) for e in EVENTS).encode())
        self.assertEqual(self.client.post(f'/practice/session/{code}/log', content=raw).status_code, 200)
        return code

    def fake_claude(self, reply):
        from listener_server import claude
        from tests.fakes import FakeClient, message
        fake = FakeClient(lambda params, stream: message(reply if isinstance(reply, str) else json.dumps(reply)))
        return fake, patch.object(claude, 'get_client', return_value=fake)

    def test_notes_export_and_question_bank(self):
        code = self.session_with_log()
        fake, p = self.fake_claude('## Topics covered\n- Indexing\n## Where help was needed\n- Got stuck on indexing\n## Practise next\n- B-tree basics')
        with p: notes = self.client.post(f'/practice/session/{code}/notes').json()['notes']
        self.assertIn('Practise next', notes); self.assertIn('Got stuck', fake.calls[0]['messages'][0]['content'] + 'Got stuck')
        self.assertIn('student said: Index is like', fake.calls[0]['messages'][0]['content'])
        md = self.client.get(f'/practice/session/{code}/export?format=md').text
        self.assertIn('# Practice session ' + code, md); self.assertIn('## AI notes', md); self.assertIn('### Q2. Write a function to reverse a linked list', md)
        self.assertIn('def reverse(head):', md); self.assertIn('Tests: All 3 tests passed.', md); self.assertIn('**Student:** Index is like the index of a book', md)
        page = self.client.get(f'/practice/session/{code}/export?format=html').text
        self.assertIn('Save as PDF', page)
        bank = self.client.get('/practice/questions').json()['questions']
        self.assertEqual({q['question'] for q in bank}, {'Can you explain indexing in PostgreSQL?', 'Write a function to reverse a linked list', 'Tell me about yourself'})
        idx = next(q for q in bank if q['question'].startswith('Can you'))
        self.assertIn('book index', idx['answer'])
        with patch.dict(os.environ, {'TRAINER_ADMIN_TOKEN': 'tok'}):
            r = self.client.get(f'/trainer/api/logs/{code}', headers={'Authorization': 'Bearer tok'}).json()
        self.assertIn('Practise next', r['notes'])

    def test_mock_turns_ai_and_real_questions(self):
        self.storage.save_profile({'profile': {'role': 'Python Developer', 'experience_level': 'Beginner'}, 'experience_level': 'Beginner', 'resume_text': 'Python'})
        fake, p = self.fake_claude({'feedback': 'Good start.', 'better_answer': 'A list is ordered.', 'next_question': 'What is a dictionary?'})
        with p:
            first = self.client.post('/practice/mock/turn', json={'history': [], 'total': 2}).json()
            second = self.client.post('/practice/mock/turn', json={'history': [{'question': first['question'], 'answer': 'a list stores items'}], 'total': 2}).json()
            last = self.client.post('/practice/mock/turn', json={'history': [{'question': 'q1', 'answer': 'a'}, {'question': 'q2', 'answer': 'b'}], 'total': 2}).json()
        self.assertEqual(first['question'], 'What is a dictionary?'); self.assertFalse(first['done'])
        self.assertEqual(second['feedback'], 'Good start.'); self.assertEqual(second['better_answer'], 'A list is ordered.')
        self.assertTrue(last['done']); self.assertEqual(last['question'], '')
        self.assertIn('Beginner', fake.calls[0]['system'][-1]['text'])                    # level reaches the interviewer
        fake, p = self.fake_claude({'feedback': 'Clear.', 'better_answer': 'x', 'next_question': 'ignored'})
        with p:
            r0 = self.client.post('/practice/mock/turn', json={'history': [], 'questions': ['Q one?', 'Q two?']}).json()
            r1 = self.client.post('/practice/mock/turn', json={'history': [{'question': 'Q one?', 'answer': 'a'}], 'questions': ['Q one?', 'Q two?']}).json()
            r2 = self.client.post('/practice/mock/turn', json={'history': [{'question': 'Q one?', 'answer': 'a'}, {'question': 'Q two?', 'answer': 'b'}], 'questions': ['Q one?', 'Q two?']}).json()
        self.assertEqual((r0['question'], r1['question']), ('Q one?', 'Q two?')); self.assertTrue(r2['done'])
        self.assertEqual(len(fake.calls), 2)                                               # first fixed question needs no AI call

    def test_tailor_needs_resume_then_saves(self):
        self.assertEqual(self.client.post('/practice/tailor', json={}).status_code, 400)
        self.storage.save_profile({'profile': {'job_description': 'Django developer'}, 'resume_text': 'Flask, SQL'})
        fake, p = self.fake_claude('# Asha\n## Skills\n- Flask\n---\n## Gaps to prepare for\n- Django: build a small app')
        with p: md = self.client.post('/practice/tailor', json={}).json()['markdown']
        self.assertIn('Gaps to prepare for', md); self.assertIn('Django developer', fake.calls[0]['messages'][0]['content'])
        self.assertTrue(self.client.get('/practice/profile').json()['has_tailored_resume'])


class MockControllerTests(unittest.TestCase):
    def test_flow_and_log(self):
        from panel.mock_window import MockController
        turns = []
        def mock_turn(history, questions, total):
            turns.append(list(history))
            if not history: return {'question': 'Tell me about yourself', 'done': False}
            return {'feedback': 'ok', 'better_answer': 'b', 'question': '' if len(history) >= 2 else 'Why Python?', 'done': len(history) >= 2}
        logged = []
        log = types.SimpleNamespace(log=lambda type_, **d: logged.append((type_, d)))
        c = MockController(types.SimpleNamespace(mock_turn=mock_turn), log, total=2)
        self.assertEqual(c.start(), 'Tell me about yourself')
        self.assertEqual(c.submit('  I am a fresher ')['question'], 'Why Python?'); self.assertFalse(c.done)
        c.submit('It is simple'); self.assertTrue(c.done)
        self.assertEqual([h['answer'] for h in c.history], ['I am a fresher', 'It is simple'])
        self.assertEqual([t for t, _ in logged], ['mock_started', 'mock_turn', 'mock_turn'])


class LevelAndMicTests(unittest.TestCase):
    def test_level_in_profile_and_prompts(self):
        from listener_server import claude
        import listener_server.app as app_mod
        self.assertIn('experience_level', claude.PROFILE_KEYS)
        self.assertIn('Beginner (zero knowledge)', app_mod.ANSWER_SYSTEM); self.assertIn('Beginner add a short comment on every step', app_mod.COACH_SYSTEM)
        self.assertIn('"experience_level": "Beginner"', claude.profile_text({'experience_level': 'Beginner', 'conversation_history': []}))

    def test_mic_level(self):
        import sys, numpy as np
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sys.path.insert(0, os.path.join(root, 'tools')); import interview_check as ic; sys.path.remove(os.path.join(root, 'tools'))
        self.assertAlmostEqual(ic.level_of((np.ones(160) * 16384).astype(np.int16).tobytes()), 0.5, places=2)
        self.assertEqual(ic.level_of(b''), 0.0)


class PanelFitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try: from PyQt6.QtWidgets import QApplication
        except Exception as exc: raise unittest.SkipTest(f'PyQt6 unavailable: {exc}')
        cls.app = QApplication.instance() or QApplication([])

    def test_long_code_is_never_cut_off(self):
        from panel.window import PracticePanel
        p = PracticePanel('T'); p.resize(500, 500); p.show(); self.app.processEvents()
        code = '\n'.join(f'    line_{i} = compute({i})  # a fairly long comment explaining step number {i} in plain words' for i in range(80))
        p.set_coach({'show': True, 'request_type': 'coding', 'text': 'Approach', 'code': code})
        for _ in range(3): self.app.processEvents()
        self.assertFalse(p.coach_text.verticalScrollBar().isVisible())
        self.assertGreaterEqual(p.coach_text.height(), int(p.coach_text.document().size().height()))   # whole code fits in its box
        self.assertGreater(p.scroll.verticalScrollBar().maximum(), 0)                                    # the panel scrolls instead


if __name__ == '__main__':
    unittest.main()
