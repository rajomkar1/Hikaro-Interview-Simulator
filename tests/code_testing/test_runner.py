import unittest
from code_testing.runner import BackgroundCodeRunner
class RunnerTests(unittest.TestCase):
 def setUp(self):self.r=BackgroundCodeRunner(timeout=5)
 def test_python_success(self):
  x=self.r.run('print("practice smoke test")','python');self.assertTrue(x['ok']);self.assertIn('practice smoke test',x['stdout'])
 def test_python_runtime_failure(self):
  x=self.r.run('raise ValueError("bad")','python');self.assertFalse(x['ok']);self.assertIn('ValueError',x['stderr'])
 def test_sql_executes_in_memory(self):
  x=self.r.run('CREATE TABLE t(x); INSERT INTO t VALUES(4);','sql',[{'query':'SELECT x FROM t','description':'verify'}]);self.assertTrue(x['ok']);self.assertEqual(x['outputs'][0]['rows'],[(4,)])
 def test_excel_not_claimed_executed(self):
  x=self.r.run('=SUM(A1:A2)','excel');self.assertFalse(x['supported'])
if __name__=='__main__':unittest.main()
