"""Groq provider (AI_PROVIDER=groq / STT_PROVIDER=groq) - request shapes and wiring, no network."""
import io, json, os, types, unittest
from unittest.mock import patch

GROQ_ENV = {'AI_PROVIDER': 'groq', 'GROQ_API_KEY': 'gsk_test', 'GROQ_VISION_MODEL': '', 'GROQ_MAX_OUTPUT_TOKENS': '2048'}


class Resp:
    def __init__(self, body=None, lines=None): self.body = body; self.lines = lines or []
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self): return json.dumps(self.body).encode()
    def __iter__(self): return iter(self.lines)


class GroqBodyTests(unittest.TestCase):
    def test_model_roles_schema_reasoning_and_caps(self):
        from listener_server import groq_client as g
        with patch.dict(os.environ, GROQ_ENV):
            body, model = g.build_body('claude-haiku-5-5', 'SYS', [{'role': 'user', 'content': [{'type': 'text', 'text': 'q'}]}], 8000,
                                       effort='low', json_schema={'type': 'object'}, profile='{"resume_facts":["x"]}', thinking_off=True)
            self.assertEqual(model, 'openai/gpt-oss-20b')
            self.assertEqual(body['max_completion_tokens'], 2048)                 # capped for Groq rate limits
            self.assertEqual(body['response_format']['type'], 'json_schema'); self.assertTrue(body['response_format']['json_schema']['strict'])
            self.assertEqual(body['reasoning_effort'], 'low'); self.assertEqual(body['reasoning_format'], 'hidden')
            self.assertNotIn('include_reasoning', body); self.assertNotIn('temperature', body)
            self.assertEqual(body['messages'][0]['role'], 'system'); self.assertIn('resume_facts', body['messages'][0]['content'])
            self.assertEqual(body['messages'][1]['content'], 'q')
            body2, model2 = g.build_body('claude-opus-5-5', 'SYS', [{'role': 'user', 'content': 'q'}], 500, effort='high')
            self.assertEqual(model2, 'openai/gpt-oss-120b'); self.assertEqual(body2['reasoning_effort'], 'high')

    def test_images_dropped_without_vision_model_and_sent_with_one(self):
        from listener_server import groq_client as g
        msg = [{'role': 'user', 'content': [{'type': 'text', 'text': 'what is on screen'}, {'type': 'image', 'source': {'media_type': 'image/jpeg', 'data': 'AAA'}}]}]
        with patch.dict(os.environ, GROQ_ENV):
            body, model = g.build_body('claude-opus-5-5', 'S', msg, 100)
            self.assertEqual(body['messages'][1]['content'], 'what is on screen')
        with patch.dict(os.environ, {**GROQ_ENV, 'GROQ_VISION_MODEL': 'qwen/qwen3.8-27b'}):
            body, model = g.build_body('claude-opus-5-5', 'S', msg, 100, json_schema={'type': 'object'})
            self.assertEqual(model, 'qwen/qwen3.8-27b')
            self.assertEqual(body['messages'][1]['content'][1]['image_url']['url'], 'data:image/jpeg;base64,AAA')
            self.assertEqual(body['response_format'], {'type': 'json_object'})        # non-strict model: JSON mode
            self.assertIn('JSON schema', body['messages'][0]['content'])


class GroqCallTests(unittest.TestCase):
    def test_complete_parses_and_maps_shape(self):
        from listener_server import claude
        sent = []
        def fake(req, timeout=None):
            sent.append((req.full_url, json.loads(req.data), req.headers))
            return Resp({'model': 'openai/gpt-oss-20b', 'choices': [{'message': {'content': '{"a": 1}'}, 'finish_reason': 'stop'}],
                         'usage': {'prompt_tokens': 50, 'completion_tokens': 9}})
        with patch.dict(os.environ, GROQ_ENV), patch('urllib.request.urlopen', fake):
            msg = claude.complete('', 'claude-haiku-5-5', 'S', [{'role': 'user', 'content': 'q'}], json_schema={'type': 'object'})
        self.assertEqual(claude.json_of(msg), {'a': 1}); self.assertEqual(msg['usage']['input_tokens'], 50)
        self.assertTrue(sent[0][0].endswith('/openai/v1/chat/completions')); self.assertEqual(sent[0][2]['Authorization'], 'Bearer gsk_test')

    def test_stream_text_and_meta(self):
        from listener_server import claude
        lines = [b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n', b'data: {"choices":[{"delta":{"content":"Index is "}}]}\n',
                 b'data: {"choices":[{"delta":{"content":"a book index."}}],"x_groq":{"usage":{"prompt_tokens":40,"completion_tokens":6}}}\n', b'data: [DONE]\n']
        with patch.dict(os.environ, GROQ_ENV), patch('urllib.request.urlopen', return_value=Resp(lines=lines)):
            events = list(claude.stream('', 'claude-opus-5-5', 'S', [{'role': 'user', 'content': 'q'}]))
        self.assertEqual(''.join(v for k, v in events if k == 'text'), 'Index is a book index.')
        meta = events[-1][1]; self.assertEqual(meta['model'], 'openai/gpt-oss-120b'); self.assertEqual(meta['usage']['output_tokens'], 6)

    def test_rate_limit_retry_and_missing_key(self):
        from listener_server import groq_client as g, claude
        import urllib.error
        calls = []
        def fake(req, timeout=None):
            calls.append(1)
            if len(calls) == 1: raise urllib.error.HTTPError('u', 429, 'rate', {'retry-after': '0'}, io.BytesIO(b'429'))
            return Resp({'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]})
        with patch.dict(os.environ, GROQ_ENV), patch('urllib.request.urlopen', fake):
            self.assertEqual(claude.text_of(g.complete('claude-opus-5-5', 'S', [{'role': 'user', 'content': 'q'}], sleep=lambda s: None)), 'ok')
        self.assertEqual(len(calls), 2)
        with patch.dict(os.environ, {**GROQ_ENV, 'GROQ_API_KEY': ''}):
            with self.assertRaises(claude.ClaudeError): g.complete('claude-opus-5-5', 'S', [{'role': 'user', 'content': 'q'}])

    def test_transcribe_multipart_and_confidence(self):
        from listener_server import groq_client as g
        seen = []
        def fake(req, timeout=None):
            seen.append(req)
            return Resp({'text': ' What is indexing? ', 'segments': [{'avg_logprob': -0.1}, {'avg_logprob': -0.3}]})
        with patch.dict(os.environ, GROQ_ENV), patch('urllib.request.urlopen', fake):
            text, conf = g.transcribe(b'RIFFwav', language='multi', prompt='Terms: Postgres')
        self.assertEqual(text, 'What is indexing?'); self.assertAlmostEqual(conf, 0.823, places=2)
        req = seen[0]; body = req.data.decode('latin-1')
        self.assertTrue(req.full_url.endswith('/audio/transcriptions')); self.assertIn('multipart/form-data', req.headers['Content-type'])
        self.assertIn('whisper-large-v3-turbo', body); self.assertIn('verbose_json', body); self.assertNotIn('name="language"', body)
        self.assertIn('Terms: Postgres', body)


class GroqServerWiringTests(unittest.TestCase):
    def test_endpoints_use_groq_and_screen_off_without_vision(self):
        import listener_server.app as app_mod
        from fastapi.testclient import TestClient
        classification = {"speech_type": "new_question", "round_type": "technical", "difficulty": "easy", "topic_source": "general_concept",
                          "language": "english", "confidence": "high", "reason": "", "project_name": "", "referenced_question": "",
                          "screen_context": "", "problem_statement": "", "matched_candidate_id": "", "match_confidence": "none"}
        posted = []
        def fake(req, timeout=None):
            posted.append(req.full_url)
            return Resp({'choices': [{'message': {'content': json.dumps(classification)}, 'finish_reason': 'stop'}]})
        client = TestClient(app_mod.app)
        with patch.dict(os.environ, GROQ_ENV), patch.object(app_mod, 'ANTHROPIC_API_KEY', ''), patch('urllib.request.urlopen', fake):
            self.assertEqual(client.get('/health').json()['provider'], 'groq')
            r = client.post('/listener/classify', json={'text': 'What is indexing?', 'context': {}})
            self.assertEqual(r.status_code, 200); self.assertEqual(r.json()['classification']['speech_type'], 'new_question')
            r = client.post('/screen/describe', json={'screen': {'base64': 'x'}})
            self.assertFalse(r.json()['relevant'])
            self.assertEqual(len(posted), 1)                                   # screen description made no call
            r = client.post('/answer/warmup', json={'context': {}})
            self.assertEqual(r.status_code, 200); self.assertEqual(len(posted), 1)   # nothing to warm on Groq

    def test_transcribe_endpoint(self):
        import listener_server.app as app_mod
        from listener_server import groq_client
        from fastapi.testclient import TestClient
        with patch.dict(os.environ, GROQ_ENV), patch.object(groq_client, 'transcribe', return_value=('hello there', 0.9)) as t:
            r = TestClient(app_mod.app).post('/stt/transcribe?language=en&prompt=Terms', content=b'RIFFdata', headers={'Content-Type': 'audio/wav'})
        self.assertEqual(r.json(), {'text': 'hello there', 'confidence': 0.9}); self.assertEqual(t.call_args.args, (b'RIFFdata', 'en', 'Terms'))


class GroqDesktopSTTTests(unittest.TestCase):
    def test_server_transcriber_and_connection_selection(self):
        import numpy as np
        from stt.groq_stt import ServerWhisperTranscriber, connection_for, float_audio_to_wav
        from stt.whisper_local import WhisperLocalConnection
        seen = []
        def fake(req, timeout=None):
            seen.append(req); return Resp({'text': 'what is SQL', 'confidence': 0.77})
        with patch('urllib.request.urlopen', fake):
            text, conf = ServerWhisperTranscriber(endpoint='http://srv', language='multi', vocabulary=['Postgres'])(np.zeros(16000, dtype=np.float32))
        self.assertEqual((text, conf), ('what is SQL', 0.77))
        self.assertTrue(seen[0].full_url.startswith('http://srv/stt/transcribe?')); self.assertIn('Postgres', seen[0].full_url)
        self.assertEqual(seen[0].data[:4], b'RIFF'); self.assertEqual(len(float_audio_to_wav(np.zeros(16000, dtype=np.float32))), 44 + 32000)
        cfg = types.SimpleNamespace(provider='groq', language='multi', vocabulary=[], endpointing_ms=300, whisper_interim=False,
                                    whisper_model='small', whisper_device='cpu', whisper_compute_type='int8')
        conn = connection_for(cfg, types.SimpleNamespace(rate=16000, channels=1, speaker='interviewer'), None, None)
        self.assertIsInstance(conn, WhisperLocalConnection); self.assertIsInstance(conn.transcriber, ServerWhisperTranscriber)
        from stt.config import STTConfig
        c = STTConfig(); c.provider = 'groq'; c.api_key = ''; c.proxy_url = ''; c.validate()   # no Deepgram key needed


if __name__ == '__main__':
    unittest.main()
