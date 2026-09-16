import os
import unittest
from unittest.mock import patch
from response_diagnostic import sanitize,request_summary
class DiagnosticTests(unittest.TestCase):
    def test_secrets_removed(self):
        with patch.dict(os.environ,{'AI_API_KEY':'secret-test-12345','GH_TOKEN':'github-test-12345'}):
            v=sanitize({'error':{'message':'secret-test-12345 github-test-12345 Bearer abcdefg','type':'bad_request','param':'store','code':'unsupported'},'Authorization':'Bearer abcdefg'})
            self.assertNotIn('secret-test-12345',str(v));self.assertNotIn('github-test-12345',str(v));self.assertNotIn('abcdefg',str(v));self.assertEqual(v['error']['param'],'store')
    def test_summary_omits_context(self):
        s=request_summary({'model':'same','instructions':'JSON sensitive text','input':[{'role':'user','content':[{'type':'input_text','text':'private data'}]}],'store':False})
        self.assertNotIn('private data',str(s));self.assertNotIn('sensitive text',str(s));self.assertFalse(s['store'])
