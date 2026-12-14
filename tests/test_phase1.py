"""Phase 1: open connections, one-button start + profile, document search, private chat, question hint,
hotkeys, panel controls, interview check."""
import http.server, io, json, os, socket, sys, tempfile, threading, time, types, unittest, urllib.error, urllib.request
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------- open connections ----------------
class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    ports = set()
    def log_message(self, *a): pass
    def do_POST(self):
        _Handler.ports.add(self.client_address[1])
        length = int(self.headers.get('Content-Length', 0)); self.rfile.read(length)
        if self.path == '/stream':
            body = b''.join(b'data: {"type":"text","text":"x"}\n' for _ in range(200))
        else:
            body = b'{"ok": true}'
        self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)


class ConnectionReuseTests(unittest.TestCase):
    def setUp(self):
        _Handler.ports = set()
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'

    def tearDown(self): self.server.shutdown(); self.server.server_close()

    def test_requests_reuse_one_open_connection(self):
        import answer.net as net
        net._pool.clear()
        with patch.object(net, 'LOOPBACK', set()), patch.dict(os.environ, {'NET_POOL': 'true', 'HTTPS_PROXY': '', 'https_proxy': '', 'HTTP_PROXY': '', 'http_proxy': ''}):
            for _ in range(5):
                with net.urlopen_retry(lambda: urllib.request.Request(self.url + '/json', data=b'{}', method='POST'), timeout=5) as r:
                    self.assertEqual(json.loads(r.read()), {'ok': True})
            self.assertEqual(len(_Handler.ports), 1)                       # 5 requests, one connection
            with net.urlopen_retry(lambda: urllib.request.Request(self.url + '/stream', data=b'{}', method='POST'), timeout=5) as r:
                next(iter(r))                                                # cancelled stream: read one line only
            self.assertEqual(sum(len(v) for v in net._pool.values()), 0)     # half-read connection is closed, never reused
            with net.urlopen_retry(lambda: urllib.request.Request(self.url + '/json', data=b'{}', method='POST'), timeout=5) as r: r.read()
            self.assertEqual(len(_Handler.ports), 2)

    def test_loopback_server_uses_plain_requests(self):
        import answer.net as net
        self.assertFalse(net._use_pool('http://127.0.0.1:8765/answer/stream'))
        with patch.dict(os.environ, {'NET_POOL': 'true', 'HTTPS_PROXY': '', 'https_proxy': '', 'HTTP_PROXY': '', 'http_proxy': ''}):
            self.assertTrue(net._use_pool('https://ai.example-center.in/answer/stream'))

    def test_sdk_connections_stay_open_between_questions(self):
        from listener_server import claude
        claude._clients.clear()
        pool = claude.get_client('k')._client._transport._pool
        self.assertEqual(pool._keepalive_expiry, claude.KEEPALIVE_SECONDS); self.assertGreaterEqual(claude.KEEPALIVE_SECONDS, 60)


# ---------------- one-button start + profile ----------------
class ProfileAndStartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        import trainer.storage as storage
        self.patches = [patch.object(storage, 'DB_PATH', os.path.join(self.tmp, 'db.sqlite3')),
                        patch.object(storage, 'KEY_PATH', os.path.join(self.tmp, 'key')), patch.object(storage, '_F', None)]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in self.patches: p.stop()

    def fake_prepare(self, role, jd, resume, background, repos):
        self.seen = (role, jd, resume, background, repos)
        return {'profile': {'role': role, 'resume_facts': ['Built a hotel booking app']}, 'prepared_questions': [{'question': 'Tell me about yourself', 'answer': 'I am a developer.'}],
                'prepared_question_count': 1, 'repositories': [], 'summary': 'Ready', 'custom_vocab': ['Django']}

    def test_prepare_profile_then_one_button_session_gets_it(self):
        import listener_server.app as app_mod
        import trainer.router as router
        from fastapi.testclient import TestClient
        client = TestClient(app_mod.app)
        self.assertEqual(client.get('/practice/profile').json(), {'prepared': False})
        with patch.object(router, 'prepare_candidate', self.fake_prepare):
            r = client.post('/practice/profile', data={'role': 'Python Developer', 'job_description': 'Django, SQL', 'instructions': 'Fresher', 'github_repos': ''},
                            files=[('resume', ('cv.txt', b'Python, Django, hotel booking app', 'text/plain')),
                                   ('documents', ('notes.md', b'Indexing: B-tree indexes speed up lookups.', 'text/markdown'))])
        self.assertEqual(r.status_code, 200, r.text); self.assertEqual(r.json()['documents'], ['notes.md'])
        self.assertIn('hotel booking', self.seen[2]); self.assertIn('B-tree', self.seen[3])          # docs inform preparation
        status = client.get('/practice/profile').json()
        self.assertTrue(status['prepared']); self.assertEqual(status['role'], 'Python Developer'); self.assertTrue(status['has_resume'])
        start = client.post('/practice/start', json={}).json()
        self.assertTrue(start['prepared'])
        ctx = client.get(f"/practice/session/{start['code']}").json()['context']
        self.assertEqual(ctx['documents'][0]['name'], 'notes.md'); self.assertIn('Python, Django', ctx['resume_text'])

    def test_remote_self_service_needs_trainer_token(self):
        from fastapi import HTTPException
        import trainer.router as router
        remote = types.SimpleNamespace(client=types.SimpleNamespace(host='10.1.2.3'), headers={})
        with patch.dict(os.environ, {'TRAINER_ADMIN_TOKEN': 'secret', 'PRACTICE_SELF_SERVICE': 'false'}):
            with self.assertRaises(HTTPException): router._self_service(remote)
        with patch.dict(os.environ, {'PRACTICE_SELF_SERVICE': 'true'}): router._self_service(remote)   # allowed on a shared server

    def test_desktop_client_upload_over_real_http(self):
        import uvicorn
        import listener_server.app as app_mod
        import trainer.router as router
        from trainer.client import TrainerClient
        sock = socket.socket(); sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]; sock.close()
        server = uvicorn.Server(uvicorn.Config(app_mod.app, host='127.0.0.1', port=port, log_level='warning'))
        resume = os.path.join(self.tmp, 'cv.txt'); open(resume, 'w').write('Python developer, Flask')
        doc = os.path.join(self.tmp, 'prep.txt'); open(doc, 'w').write('Docker basics')
        with patch.object(router, 'prepare_candidate', self.fake_prepare):
            t = threading.Thread(target=server.run, daemon=True); t.start()
            for _ in range(100):
                if server.started: break
                time.sleep(0.05)
            try:
                c = TrainerClient(f'http://127.0.0.1:{port}')
                result = c.save_profile(resume_path=resume, role='Backend', job_description='Flask', document_paths=[doc])
                code = c.start_session()['code']
                session = c.fetch_session(code)
            finally:
                server.should_exit = True; t.join(5)
        self.assertEqual(result['documents'], ['prep.txt']); self.assertTrue(session['prepared'])
        self.assertEqual(self.seen[0], 'Backend')


# ---------------- document search, chat, question hint ----------------
class DocumentSearchTests(unittest.TestCase):
    def test_relevant_passage_only(self):
        from answer.rag import DocumentIndex
        docs = [{'name': 'db.md', 'text': 'A B-tree index lets PostgreSQL find rows without scanning the table. ' * 5},
                {'name': 'hr.md', 'text': 'Tell the story of a conflict with a teammate using STAR. ' * 5}]
        found = DocumentIndex(docs).search('How does an index work in PostgreSQL?')
        self.assertIn('[db.md]', found); self.assertNotIn('[hr.md]', found)
        self.assertEqual(DocumentIndex([]).search('anything'), '')


class Resp:
    def __init__(self, lines): self.lines = lines
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def __iter__(self): return iter(self.lines)


class AnswerChatTests(unittest.TestCase):
    def test_passages_sent_and_chat_rewrites_answer(self):
        from answer.client import AnswerAgent
        sent = []; shown = []
        def fake(req, timeout=None):
            sent.append((req.full_url, json.loads(req.data)))
            return Resp([b'data: {"type":"text","text":"Shorter answer."}\n', b'data: [DONE]\n'])
        docs = [{'name': 'notes.md', 'text': 'Redis cache reduced API latency in the booking project. ' * 4}]
        a = AnswerAgent(callback=lambda k, v: shown.append((k, v)), context_provider=lambda: {'documents': docs})
        with patch('urllib.request.urlopen', fake):
            a.start_question({'question_id': 'q', 'text': 'Why did you use Redis cache?', 'classification': {'speech_type': 'new_question'}}, show=True, final=True)
            a._worker.join(2)
            self.assertIn('[notes.md]', sent[0][1]['context']['reference_passages'])
            self.assertNotIn('documents', sent[0][1]['context'])
            a.chat('make it shorter').join(2)
        self.assertTrue(sent[-1][0].endswith('/answer/chat')); self.assertEqual(sent[-1][1]['instruction'], 'make it shorter')
        self.assertEqual(sent[-1][1]['current_answer'], 'Shorter answer.')
        self.assertEqual([v for k, v in shown if k == 'answer'][-1], 'Shorter answer.')

    def test_chat_endpoint_streams(self):
        import listener_server.app as app_mod
        from fastapi.testclient import TestClient
        seen = []
        def fake_stream(model, system, messages, **kw):
            seen.append(messages[0]['content']); yield 'text', 'Short.'; yield 'meta', {'model': model}
        with patch.object(app_mod, 'ANTHROPIC_API_KEY', 'k'), patch.object(app_mod, '_stream', fake_stream):
            r = TestClient(app_mod.app).post('/answer/chat', json={'instruction': 'make it shorter', 'question': 'What is SQL?', 'current_answer': 'Long answer.'})
        self.assertIn('"Short."', r.text); self.assertIn('make it shorter', seen[0]); self.assertIn('Long answer.', seen[0])


class QuestionHintTests(unittest.TestCase):
    def make(self, speech='new_question'):
        from listener.agent import ListenerAgent
        events = []
        cl = types.SimpleNamespace(classify=lambda text, context=None, screen=None: (events.append({'event': '_classified'}),
                                   {'speech_type': speech, 'round_type': 'technical'})[1])
        clock = types.SimpleNamespace(now_ms=lambda: 0, log=lambda *a, **k: None)
        return ListenerAgent(clock, classifier=cl, callback=events.append, update_interval=0), events

    def test_hint_starts_before_classification_and_keeps_its_id(self):
        agent, events = self.make()
        agent.process_now({'speaker': 'interviewer', 'text': 'Walk me through your booking project', 'is_final': True, 'timestamp_ms': 0})
        names = [e['event'] for e in events]
        self.assertLess(names.index('question_hint'), names.index('_classified'))
        hint = next(e for e in events if e['event'] == 'question_hint'); committed = next(e for e in events if e['event'] == 'question_committed')
        self.assertEqual(hint['question_id'], committed['question_id']); self.assertNotIn('question_hint_cancelled', names)

    def test_wrong_hint_cancelled_and_no_hint_for_acks(self):
        from listener.agent import looks_like_question
        agent, events = self.make(speech='statement')
        agent.process_now({'speaker': 'interviewer', 'text': 'What a great project that was', 'is_final': True, 'timestamp_ms': 0})
        self.assertIn('question_hint_cancelled', [e['event'] for e in events])
        self.assertTrue(looks_like_question('Aapne Redis kyun use kiya'))
        self.assertFalse(looks_like_question('okay great')); self.assertFalse(looks_like_question('Why?'))   # too short: classifier decides

    def test_answer_agent_follows_hint(self):
        from answer.client import AnswerAgent
        a = AnswerAgent(); started = []
        a._generate = lambda qid, q, cl, token, mode: started.append(qid)
        a.on_listener_event({'event': 'question_hint', 'question_id': 'h1', 'text': 'Explain indexing in PostgreSQL', 'classification': {'speech_type': 'new_question'}})
        time.sleep(0.05); self.assertEqual(started, ['h1'])
        a.on_listener_event({'event': 'question_hint_cancelled', 'question_id': 'h1'})
        self.assertTrue(a._cancel.is_set())


# ---------------- hotkeys, panel, start window ----------------
class HotkeyTests(unittest.TestCase):
    def test_combos_and_override(self):
        fake = types.ModuleType('pynput'); kb = types.SimpleNamespace(Key=types.SimpleNamespace(f8='f8', f9='f9', f10='f10'), Listener=None, GlobalHotKeys=None)
        fake.keyboard = kb
        with patch.dict(sys.modules, {'pynput': fake, 'pynput.keyboard': kb}):
            sys.modules.pop('coach.hotkeys', None)
            import coach.hotkeys as hk
            with patch.dict(os.environ, {'HOTKEY_SOLVE': '<ctrl>+<alt>+s'}):
                h = hk.PracticeHotkeys(lambda: 0, lambda: 0, lambda: 0, on_answer=lambda: 1, on_solve=lambda: 2, on_toggle=lambda: 3)
            self.assertEqual(set(h.combo_map), {'<ctrl>+<shift>+a', '<ctrl>+<alt>+s', '<ctrl>+<shift>+h'})
        sys.modules.pop('coach.hotkeys', None)


class PanelControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try: from PyQt6.QtWidgets import QApplication
        except Exception as exc: raise unittest.SkipTest(f'PyQt6 unavailable: {exc}')
        cls.app = QApplication.instance() or QApplication([])

    def test_chat_ctrl_enter_toggle_capture_and_headline(self):
        from panel.window import PracticePanel
        p = PracticePanel('T'); p.resize(600, 600); p.show(); self.app.processEvents()
        chats, nows, vis = [], [], []
        p.chat_submitted.connect(chats.append); p.answer_now_requested.connect(lambda: nows.append(1)); p.on_visibility = vis.append
        p.chat_input.setText('make it shorter'); p._ctrl_enter(); p._ctrl_enter()
        self.assertEqual(chats, ['make it shorter']); self.assertEqual(nows, [1]); self.assertEqual(p.chat_input.text(), '')
        p.toggle_visibility(); self.assertFalse(p.isVisible()); p.toggle_visibility(); self.assertTrue(p.isVisible()); self.assertEqual(vis, [False, True])
        p.set_capture_mode(True); self.assertEqual(p.windowOpacity(), 0.0); p.set_capture_mode(False); self.assertEqual(p.windowOpacity(), 1.0)
        p.set_answer('Indexing makes lookups fast.\nIt uses a B-tree.')
        self.assertIn('font-weight:800', p.answer.toHtml().replace(' ', '').replace('font-weight:800', 'font-weight:800') or '')

    def test_start_window_profile_states(self):
        from panel.start_dialog import StartDialog
        ok = types.SimpleNamespace(profile_status=lambda: {'prepared': True, 'role': 'Data Analyst', 'prepared_question_count': 97, 'repository_count': 2, 'documents': ['a']})
        dialogs = [StartDialog(ok), StartDialog(types.SimpleNamespace(profile_status=lambda: {'prepared': False}))]
        def down(): raise OSError('refused')
        dialogs.append(StartDialog(types.SimpleNamespace(profile_status=down)))
        texts = [d.profile_label.text() for d in dialogs]
        self.assertIn('Profile ready', texts[0]); self.assertIn('No profile yet', texts[1]); self.assertIn('not reachable', texts[2])


# ---------------- interview check ----------------
class InterviewCheckTests(unittest.TestCase):
    def test_server_profile_speed_and_heard(self):
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        import interview_check as ic
        sys.path.remove(os.path.join(ROOT, 'tools'))
        class J:
            def __init__(s, obj): s.obj = obj
            def __enter__(s): return s
            def __exit__(s, *a): pass
            def read(s): return json.dumps(s.obj).encode()
            def __iter__(s): return iter([b'data: {"type":"draft","text":"A primary key"}\n', b'data: {"type":"text","text":"A primary key uniquely identifies a row."}\n', b'data: [DONE]\n'])
        def fake(req, timeout=None):
            url = req if isinstance(req, str) else req.full_url
            if url.endswith('/health'): return J({'provider': 'claude', 'configured': True, 'deepgram_configured': False, 'answer_model': 'claude-opus-5-5'})
            if url.endswith('/practice/profile'): return J({'prepared': True, 'role': 'Analyst', 'prepared_question_count': 90, 'documents': []})
            return J({})
        with patch('urllib.request.urlopen', fake), patch.dict(os.environ, {'STT_PROVIDER': 'deepgram'}):
            status, msg, info = ic.check_server(); self.assertEqual(status, ic.FAIL); self.assertIn('Deepgram key missing', msg)
            self.assertEqual(ic.check_profile()[0], ic.OK)
            status, msg = ic.check_answer_speed(); self.assertEqual(status, ic.OK); self.assertIn('First word after', msg)
        self.assertTrue(ic.heard(['This is a practice audio check']))
        self.assertFalse(ic.heard(['hello there']))


if __name__ == '__main__':
    unittest.main()
