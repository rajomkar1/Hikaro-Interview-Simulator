import unittest, json
from unittest.mock import patch
from listener.classifier import ListenerClassifier
class Response:
 def __enter__(self): return self
 def __exit__(self,*a): pass
 def read(self): return json.dumps({'classification':{'speech_type':'new_question','round_type':'technical'}}).encode()
class Tests(unittest.TestCase):
 def test_posts_context_to_server_without_client_key(self):
  with patch('urllib.request.urlopen',return_value=Response()) as open_mock:
   c=ListenerClassifier(endpoint='http://example.test')
   result=c.classify('What is SQL?',{'round_type':'technical'})
   self.assertEqual(result['speech_type'],'new_question')
   request=open_mock.call_args.args[0]
   payload=json.loads(request.data)
   self.assertEqual(payload['text'],'What is SQL?'); self.assertEqual(payload['context']['round_type'],'technical')
   self.assertNotIn('Authorization',request.headers)
if __name__=='__main__': unittest.main()
