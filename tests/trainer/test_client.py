import unittest
from trainer.client import flatten_prepared
class ClientTests(unittest.TestCase):
 def test_flatten_profile_for_agents_and_vocab(self):
  data={'code':'TEST','prepared':True,'context':{'profile':{'candidate_stack':['Python'],'resume_facts':['x']},'prepared_questions':[{'question':'q','answer':'a'}],'custom_vocab':['PostgreSQL'],'repositories':[{'name':'x'}]}}
  result=flatten_prepared(data)
  self.assertEqual(result['candidate_stack'],['Python'])
  self.assertEqual(result['prepared_questions'][0]['answer'],'a')
  self.assertEqual(result['custom_vocab'],['PostgreSQL'])
  self.assertEqual(result['trainer_session']['code'],'TEST')
if __name__=='__main__':unittest.main()
