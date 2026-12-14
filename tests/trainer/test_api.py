import unittest,tempfile,os,gzip,json
from unittest.mock import patch
from fastapi.testclient import TestClient
from trainer import storage
import listener_server.app as server
class TrainerAPITests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();storage.DB_PATH=os.path.join(self.tmp.name,'db.sqlite');storage.KEY_PATH=os.path.join(self.tmp.name,'key');storage._F=None
  os.environ['TRAINER_ADMIN_TOKEN']='test-admin-secret'
  self.client=TestClient(server.app)
 def tearDown(self):
  self.tmp.cleanup();storage._F=None;os.environ.pop('TRAINER_ADMIN_TOKEN',None)
 def test_create_validate_upload_and_review_log(self):
  h={'Authorization':'Bearer test-admin-secret'}
  r=self.client.post('/trainer/api/sessions',headers=h,json={'candidate_name':'Demo','role':'Python Dev','expiry_hours':24})
  self.assertEqual(r.status_code,200);code=r.json()['code']
  candidate=self.client.get('/practice/session/'+code)
  self.assertEqual(candidate.status_code,200);self.assertEqual(candidate.json()['role'],'Python Dev')
  raw=b'{"t":0,"type":"session_start"}\\n{"t":10,"type":"question_committed"}\\n'
  # valid JSONL gzip bytes
  raw=b'{"t":0,"type":"session_start"}\n{"t":10,"type":"question_committed"}\n'
  up=self.client.post('/practice/session/'+code+'/log',content=gzip.compress(raw),headers={'Content-Type':'application/gzip'})
  self.assertEqual(up.status_code,200);self.assertEqual(up.json()['stored_events'],2)
  view=self.client.get('/trainer/api/logs/'+code,headers=h)
  self.assertEqual(view.status_code,200);self.assertEqual(len(view.json()['events']),2)
 def test_prep_endpoint_stores_context_and_candidate_fetches_it(self):
  h={'Authorization':'Bearer test-admin-secret'}
  created=self.client.post('/trainer/api/sessions',headers=h,json={'candidate_name':'Prep Demo','role':'Analyst','expiry_hours':24})
  code=created.json()['code']
  fake={'profile':{'candidate_stack':['Python'],'resume_facts':['Fact']},'repositories':[{'name':'owner/repo'}],'prepared_questions':[{'question':'Q','answer':'A'}],'custom_vocab':['PostgreSQL'],'summary':'Prepared demo','prepared_question_count':1}
  with patch('trainer.router.prepare_candidate',return_value=fake):
   response=self.client.post('/trainer/api/sessions/'+code+'/prepare',headers=h,data={'role':'Data Scientist','job_description':'JD','background':'B','github_repos':''})
  self.assertEqual(response.status_code,200)
  fetched=self.client.get('/practice/session/'+code)
  self.assertEqual(fetched.status_code,200)
  self.assertTrue(fetched.json()['prepared'])
  self.assertEqual(fetched.json()['context']['custom_vocab'],['PostgreSQL'])
  self.assertEqual(fetched.json()['context']['prepared_questions'][0]['answer'],'A')
 def test_admin_required(self):
  self.assertEqual(self.client.get('/trainer/api/sessions').status_code,401)
if __name__=='__main__':unittest.main()
