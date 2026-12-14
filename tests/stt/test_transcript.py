import unittest, json
from stt.transcript import TranscriptProcessor
class Log:
 def __init__(self): self.events=[]; self.t=0
 def now_ms(self): return self.t
 def log(self,k,**v): self.events.append((k,v))
class TranscriptTests(unittest.TestCase):
 def test_partial_update_then_final_commit(self):
  log=Log(); out=[]; p=TranscriptProcessor('interviewer',log,out.append); p.set_audio_origin(1000)
  partial=p.process_message(json.dumps({'type':'Results','start':0.2,'is_final':False,'speech_final':False,'channel':{'alternatives':[{'transcript':'What is'}]}}))
  final=p.process_message(json.dumps({'type':'Results','start':0.2,'is_final':True,'speech_final':True,'channel':{'alternatives':[{'transcript':'What is Python?'}]}}))
  self.assertFalse(partial['is_final']); self.assertTrue(final['is_final'])
  self.assertEqual(final['timestamp_ms'],1200); self.assertEqual(final['text'],'What is Python?')
  self.assertEqual(partial['utterance_id'],final['utterance_id'])
 def test_multiple_provider_final_segments_are_aggregated(self):
  p=TranscriptProcessor('candidate',Log());
  p.process_message(json.dumps({'type':'Results','is_final':True,'speech_final':False,'channel':{'alternatives':[{'transcript':'I used'}]}}))
  final=p.process_message(json.dumps({'type':'Results','is_final':True,'speech_final':True,'channel':{'alternatives':[{'transcript':'Pandas for cleaning'}]}}))
  self.assertEqual(final['text'],'I used Pandas for cleaning')
  self.assertTrue(final['is_final'])
 def test_empty_and_non_results_ignored(self):
  p=TranscriptProcessor('candidate',Log()); self.assertIsNone(p.process_message('{bad'))
  self.assertIsNone(p.process_message(json.dumps({'type':'Metadata'})))
if __name__=='__main__': unittest.main()
