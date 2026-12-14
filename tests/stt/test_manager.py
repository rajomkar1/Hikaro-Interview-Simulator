import unittest, queue
from stt.stt_manager import STTManager
from stt.config import STTConfig
class Stream:
 def __init__(self,speaker):
  self.speaker=speaker; self.rate=48000; self.channels=1; self.live=queue.Queue()
class Log:
 def now_ms(self): return 0
 def log(self,*a,**k): pass
class Tests(unittest.TestCase):
 def test_two_independent_streams_are_created(self):
  streams=[Stream('interviewer'),Stream('candidate')]
  manager=STTManager(streams,Log(),STTConfig(proxy_url='ws://localhost:1'),callback=None)
  self.assertEqual(len(manager.inputs),2); self.assertEqual(len(manager.connections),2)
  self.assertEqual([c.input.speaker for c in manager.connections],['interviewer','candidate'])
if __name__=='__main__': unittest.main()
