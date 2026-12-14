import unittest, urllib.parse
from stt.deepgram_client import DeepgramConnection
from stt.config import STTConfig
from stt.transcript import TranscriptProcessor
class DummyInput: speaker='interviewer'; rate=48000; channels=2
class DummyLog:
 def now_ms(self): return 0
 def log(self,*a,**k): pass
class Tests(unittest.TestCase):
 def test_url_params_and_vocab(self):
  cfg=STTConfig(api_key='test',model='nova-3',language='multi',vocabulary=['Postgres','PyTorch'])
  c=DeepgramConnection(cfg,DummyInput(),TranscriptProcessor('interviewer',DummyLog()),DummyLog())
  q=urllib.parse.parse_qs(urllib.parse.urlparse(c._url()).query)
  self.assertEqual(q['keyterm'],['Postgres','PyTorch']); self.assertEqual(q['language'],['multi'])
  self.assertEqual(q['encoding'],['linear16']); self.assertEqual(q['channels'],['2'])
 def test_proxy_url_uses_proxy_and_no_auth(self):
  cfg=STTConfig(proxy_url='ws://127.0.0.1:8765/stt/stream',api_key='',language='multi')
  c=DeepgramConnection(cfg,DummyInput(),TranscriptProcessor('interviewer',DummyLog()),DummyLog())
  self.assertTrue(c._url().startswith('ws://127.0.0.1:8765/stt/stream?'))
  self.assertEqual(cfg.validate(),None)
if __name__=='__main__': unittest.main()
