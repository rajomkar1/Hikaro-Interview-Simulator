import unittest,tempfile,os,gzip,json,sqlite3
from trainer import storage
class StorageTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();storage.DB_PATH=os.path.join(self.tmp.name,'db.sqlite');storage.KEY_PATH=os.path.join(self.tmp.name,'key');storage._F=None
 def tearDown(self):self.tmp.cleanup();storage._F=None
 def test_prep_encrypted_roundtrip(self):
  storage.create_session('ABCD-EFGH','Test','Python','2026-01-01T00:00:00Z')
  profile={'prepared_questions':[{'question':'Q','answer':'A'}],'custom_vocab':['Postgres']}
  storage.save_prep('ABCD-EFGH',profile,'ready','Python Dev')
  row=storage.get_session('ABCD-EFGH')
  self.assertNotIn(b'Postgres',row['prep_blob'])
  with storage.connect() as db:
   raw=db.execute('SELECT candidate_name,role,prep_summary FROM sessions WHERE code=?',('ABCD-EFGH',)).fetchone()
  self.assertNotIn('Test',raw['candidate_name'])
  self.assertEqual(row['candidate_name'],'Test')
  self.assertEqual(storage.load_prep('ABCD-EFGH'),profile)
 def test_compressed_log_encrypted_roundtrip(self):
  storage.create_session('CODE-CODE','','','now')
  plain=b'{"t":1,"type":"session_start"}\n{"t":2,"type":"session_end"}\n'
  compressed=gzip.compress(plain)
  storage.save_log('CODE-CODE',compressed,2)
  row=storage.get_session('CODE-CODE')
  self.assertNotEqual(row['log_blob'],compressed)
  self.assertEqual(storage.read_log_events('CODE-CODE'),[{'t':1,'type':'session_start'},{'t':2,'type':'session_end'}])
if __name__=='__main__':unittest.main()
