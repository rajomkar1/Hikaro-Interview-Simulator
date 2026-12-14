import unittest
from answer.client import AnswerAgent
class Tests(unittest.TestCase):
 def test_ignores_non_question_types(self):
  a=AnswerAgent();a.on_listener_event({'event':'question_committed','text':'Please share your screen','question_id':'1','classification':{'speech_type':'instruction'}});self.assertIsNone(a._worker)
 def test_project_context_is_available_to_context_provider(self):
  a=AnswerAgent(context_provider=lambda:{'project_notes':['verified note']});self.assertEqual(a.context_provider()['project_notes'],['verified note'])
 def test_prepared_answer_exact_match(self):
  bank=[{'question':'What is Python?','answer':'Python is a high-level language.'}]
  a=AnswerAgent(context_provider=lambda:{'prepared_questions':bank})
  self.assertEqual(a._local_ready('What is Python?')[2],'Python is a high-level language.')
 def test_prepared_answer_does_not_match_short_partial(self):
  bank=[{'question':'What is Python used for in data science?','answer':'Prepared answer.'}]
  a=AnswerAgent(context_provider=lambda:{'prepared_questions':bank})
  self.assertIsNone(a._local_ready('What is Python'))
 def test_hotkey_modes(self):
  a=AnswerAgent();a._qid='q';a._last_question='What is SQL?';a._classification={'speech_type':'new_question'}
  # avoid network worker by replacing start_question
  calls=[];a.start_question=lambda event,show=False,mode='normal',final=False,force=False:calls.append(mode)
  a.hotkey('strong');a.hotkey('short');self.assertEqual(calls,['strong','short'])
if __name__=='__main__':unittest.main()
