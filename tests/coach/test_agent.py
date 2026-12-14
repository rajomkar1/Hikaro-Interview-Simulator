import unittest
from coach.agent import CoachAgent
class Tests(unittest.TestCase):
 def test_code_context_accepted(self):
  a=CoachAgent();a.set_code_context('print(1)','python');self.assertEqual(a._last_code,'print(1)');self.assertEqual(a._last_language,'python')
 def test_context_code_is_selected(self):
  a=CoachAgent(context_provider=lambda:{'code_context':{'text':'select * from t','file_name':'x.sql'}})
  a._last_code='fallback';a._last_language='python'
  # request payload is constructed synchronously before thread starts
  captured=[];a._call=lambda p:captured.append(p)
  a.request('coding','SQL question')
  import time;time.sleep(.05)
  self.assertEqual(captured[0]['code'],'select * from t')
if __name__=='__main__':unittest.main()
