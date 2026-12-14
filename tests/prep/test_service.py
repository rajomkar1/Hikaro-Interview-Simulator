import unittest
from prep.service import extract_document, github_repo_info, PrepError
class PrepTests(unittest.TestCase):
 def test_text_resume_extraction(self):
  self.assertEqual(extract_document('resume.txt',b'Python, SQL'), 'Python, SQL')
 def test_reject_unsupported_file(self):
  with self.assertRaises(PrepError):extract_document('resume.exe',b'bad')
 def test_only_public_github_url_shape(self):
  with self.assertRaises(PrepError):github_repo_info('https://gitlab.com/a/b')
if __name__=='__main__':unittest.main()
