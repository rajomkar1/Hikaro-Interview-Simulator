import unittest
from stt.config import STTConfig
class Tests(unittest.TestCase):
 def test_proxy_configuration_valid_without_client_key(self):
  self.assertIsNone(STTConfig(proxy_url='ws://localhost:1').validate())
 def test_requires_key_or_proxy(self):
  with self.assertRaises(ValueError): STTConfig(api_key='',proxy_url='').validate()
if __name__=='__main__': unittest.main()
