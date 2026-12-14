"""Easy API-key/provider settings, and both people speaking at the same time."""
import asyncio, io, os, shutil, sys, tempfile, threading, time, types, unittest, urllib.error
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, 'listener_server'))
        for src, dst in (('.env.example', '.env.example'), ('listener_server/.env.example', 'listener_server/.env.example')):
            shutil.copy(os.path.join(ROOT, src), os.path.join(self.tmp, dst))
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        import easy
        self.easy = easy
        self.patches = [patch.object(easy, 'ROOT', self.tmp), patch.object(easy, 'SERVER_DIR', os.path.join(self.tmp, 'listener_server')),
                        patch.object(easy, 'SERVER_ENV', os.path.join(self.tmp, 'listener_server', '.env')),
                        patch.object(easy, 'APP_ENV', os.path.join(self.tmp, '.env'))]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in self.patches: p.stop()
        sys.path.remove(os.path.join(ROOT, 'tools')); shutil.rmtree(self.tmp)

    def answers(self, *values):
        it = iter(values); return lambda prompt='': next(it)

    def test_first_run_then_change_single_key_and_providers(self):
        e = self.easy
        self.assertTrue(e.configure(ask=self.answers('1', 'sk-ant-AAA111222333', 'dg-key-123456789')))
        c = e.current(); self.assertEqual((c['ai'], c['stt']), ('claude', 'deepgram')); self.assertEqual(e.missing_keys(), [])
        self.assertEqual(c['keys']['ANTHROPIC_API_KEY'], 'sk-ant-…2333')          # masked
        self.assertTrue(e.configure(ask=lambda p='': self.fail('asked again')))   # nothing asked on the next start
        # change only the Deepgram key, keep everything else
        changed = e.settings_menu(ask=self.answers('4', 'dg-NEW-KEY-987654', '8'))
        self.assertTrue(changed)
        self.assertEqual(e.read_env(e.SERVER_ENV)['DEEPGRAM_API_KEY'], 'dg-NEW-KEY-987654')
        self.assertEqual(e.read_env(e.SERVER_ENV)['ANTHROPIC_API_KEY'], 'sk-ant-AAA111222333')
        # mixed setup: Claude answers + Groq speech-to-text needs a Groq key before leaving settings
        e.settings_menu(ask=self.answers('2', '2', '8', '5', 'gsk_GROQ123', '8'))
        self.assertEqual(e.current()['stt'], 'groq'); self.assertIn('GROQ_API_KEY', e.needed_keys())
        # cheaper testing preset
        e.settings_menu(ask=self.answers('6', '3', '8'))
        server = e.read_env(e.SERVER_ENV)
        self.assertEqual((server['ANSWER_MODEL'], server['CLAUDE_FAST_MODE']), ('claude-haiku-5-5', 'false'))
        self.assertEqual(e.current()['quality'], 'cheap')

    def test_bad_key_format_not_saved(self):
        e = self.easy; e.ensure_env_files()
        self.assertFalse(e.set_key('ANTHROPIC_API_KEY', ask=lambda p='': 'gsk_wrong_provider'))
        self.assertFalse(e.has_key('ANTHROPIC_API_KEY'))

    def test_online_key_check(self):
        e = self.easy
        class Ok:
            def __enter__(s): return s
            def __exit__(s, *a): pass
        seen = []
        def fake(req, timeout=None):
            seen.append((req.full_url, dict(req.headers)))
            if 'deepgram' in req.full_url: raise urllib.error.HTTPError(req.full_url, 401, 'no', {}, io.BytesIO(b''))
            return Ok()
        with patch('urllib.request.urlopen', fake):
            self.assertEqual(e.check_key('ANTHROPIC_API_KEY', 'sk-ant-x'), (True, 'works'))
            self.assertEqual(e.check_key('DEEPGRAM_API_KEY', 'dg'), (False, 'rejected (wrong or revoked key)'))
        self.assertIn('api.anthropic.com/v1/models', seen[0][0]); self.assertEqual(seen[1][1]['Authorization'], 'Token dg')
        self.assertEqual(e.check_key('GROQ_API_KEY', ''), (False, 'not set'))


class ServerRestartTests(unittest.TestCase):
    def test_settings_change_restarts_the_running_server(self):
        try: import psutil  # noqa: F401
        except ImportError: self.skipTest('psutil unavailable')
        tmp = tempfile.mkdtemp(); shutil.copytree(ROOT, os.path.join(tmp, 'p'), ignore=shutil.ignore_patterns('.venv*', 'sessions*', '__pycache__'))
        proj = os.path.join(tmp, 'p'); sys.path.insert(0, os.path.join(proj, 'tools'))
        sys.modules.pop('easy', None)
        import easy
        try:
            easy.ensure_env_files()
            easy.set_env(easy.SERVER_ENV, {'AI_PROVIDER': 'groq', 'GROQ_API_KEY': 'gsk_test'})
            first = easy.start_server(wait_seconds=30); self.assertEqual(first['provider'], 'groq')
            easy.set_env(easy.SERVER_ENV, {'AI_PROVIDER': 'claude', 'ANTHROPIC_API_KEY': 'sk-ant-test'})
            second = easy.start_server(wait_seconds=30, restart=True)
            self.assertEqual(second['provider'], 'claude')                    # new settings applied without closing windows by hand
        finally:
            easy.stop_server(); sys.path.remove(os.path.join(proj, 'tools')); sys.modules.pop('easy', None); shutil.rmtree(tmp, ignore_errors=True)


class Clock:
    def __init__(self): self.t = 0; self.events = []
    def now_ms(self): return self.t
    def log(self, type_, **data): self.events.append({'type': type_, **data})


class EchoFilterTests(unittest.TestCase):
    def make(self):
        from listener.agent import ListenerAgent
        events = []
        cl = types.SimpleNamespace(classify=lambda text, context=None, screen=None: {'speech_type': 'new_question', 'round_type': 'technical'})
        return ListenerAgent(Clock(), classifier=cl, callback=events.append, update_interval=0), events

    def test_speaker_bleed_is_dropped_real_overlap_kept(self):
        agent, events = self.make()
        agent.log.t = 1000
        agent.on_transcript({'speaker': 'interviewer', 'text': 'Can you explain how indexing works in PostgreSQL', 'is_final': False, 'timestamp_ms': 0})
        # microphone hears the speakers a moment later
        agent.log.t = 1300
        agent.on_transcript({'speaker': 'candidate', 'text': 'explain how indexing works in postgres', 'is_final': True, 'timestamp_ms': 1200})
        self.assertIn('candidate_echo_dropped', [e['event'] for e in events])
        self.assertEqual(agent.snapshot()['candidate_last_said'], '')
        # the student really talks over the interviewer: kept
        agent.log.t = 1600
        agent.on_transcript({'speaker': 'candidate', 'text': 'Sorry, should I talk about B-tree indexes first?', 'is_final': True, 'timestamp_ms': 1500})
        self.assertEqual(agent.snapshot()['candidate_last_said'], 'Sorry, should I talk about B-tree indexes first?')
        # short replies are never treated as echo; old interviewer speech no longer counts
        agent.on_transcript({'speaker': 'candidate', 'text': 'Okay sure', 'is_final': True, 'timestamp_ms': 1700})
        self.assertEqual(agent.snapshot()['candidate_last_said'], 'Okay sure')
        agent.log.t = 20000
        agent.on_transcript({'speaker': 'candidate', 'text': 'indexing works in PostgreSQL by using B-trees', 'is_final': True, 'timestamp_ms': 19000})
        self.assertEqual(agent.snapshot()['candidate_last_said'], 'indexing works in PostgreSQL by using B-trees')

    def test_can_be_turned_off(self):
        with patch.dict(os.environ, {'ECHO_FILTER': 'false'}):
            agent, events = self.make()
        agent.on_transcript({'speaker': 'interviewer', 'text': 'What is a primary key in SQL', 'is_final': False, 'timestamp_ms': 0})
        agent.on_transcript({'speaker': 'candidate', 'text': 'what is a primary key', 'is_final': True, 'timestamp_ms': 0})
        self.assertEqual(agent.snapshot()['candidate_last_said'], 'what is a primary key')


class OverlapTranscriptionTests(unittest.TestCase):
    def test_slow_transcription_does_not_block_listening_and_keeps_order(self):
        import numpy as np
        from stt.whisper_local import WhisperLocalConnection
        from stt.transcript import TranscriptProcessor
        out = []; calls = []
        def slow_transcriber(audio):
            calls.append(len(audio)); time.sleep(0.4); return f'utterance {len(calls)}', 0.9
        cfg = types.SimpleNamespace(endpointing_ms=300, whisper_interim=False, queue_poll_seconds=0.01, whisper_model='small')
        conn = WhisperLocalConnection(cfg, types.SimpleNamespace(rate=16000, channels=1, speaker='candidate'),
                                      TranscriptProcessor('candidate', Clock(), out.append), Clock(), transcriber=slow_transcriber)
        def chunk(level):
            return (np.sin(np.arange(1600) / 5.0) * level * 32767).astype(np.int16).tobytes()
        feed_times = []
        async def run():
            ts = 0
            for level in [0.0005] * 3 + [0.3] * 6 + [0.0005] * 6 + [0.3] * 6 + [0.0005] * 6:   # two utterances, 0.6 s pause
                t0 = time.monotonic(); await conn.feed(ts, chunk(level)); feed_times.append(time.monotonic() - t0); ts += 100
            await conn.drain()
        asyncio.run(run())
        self.assertLess(max(feed_times), 0.1)                                      # feeding never waited for the 0.4 s transcription
        self.assertEqual([e['text'] for e in out if e['is_final']], ['utterance 1', 'utterance 2'])   # order kept


if __name__ == '__main__':
    unittest.main()
