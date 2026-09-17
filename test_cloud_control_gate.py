import unittest,os,json,base64
from unittest.mock import patch
from cloud_control_gate import admit
class CloudControlTests(unittest.TestCase):
 def fetch(self,c):return lambda req:{'content':base64.b64encode(json.dumps(c).encode()).decode()}
 def test_local_no_network(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'false'}):self.assertIsNone(admit(True))
 def test_paused(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):
   with self.assertRaisesRegex(RuntimeError,'paused'):admit(fetch=self.fetch({'version':1,'paused':True,'ai_enabled':True,'publishing_disabled':True}))
 def test_ai_off(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):
   with self.assertRaisesRegex(RuntimeError,'ai_disabled'):admit(True,fetch=self.fetch({'version':1,'paused':False,'ai_enabled':False,'publishing_disabled':True}))
 def test_autonomous_off(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):
   with self.assertRaisesRegex(RuntimeError,'autonomy_disabled'):admit(autonomous=True,fetch=self.fetch({'version':1,'paused':False,'ai_enabled':False,'autonomous_operation':False,'publishing_disabled':True}))
 def test_autonomous_on(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):self.assertTrue(admit(autonomous=True,fetch=self.fetch({'version':1,'paused':False,'ai_enabled':False,'autonomous_operation':True,'publishing_disabled':True}))['autonomous_operation'])
 def test_allow_without_ai(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):self.assertFalse(admit(fetch=self.fetch({'version':1,'paused':False,'ai_enabled':False,'publishing_disabled':True}))['paused'])
 def test_invalid_or_publish_open(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):
   for c in [{},{'version':1,'paused':False,'ai_enabled':True,'publishing_disabled':False}]:
    with self.assertRaisesRegex(RuntimeError,'unavailable'):admit(True,fetch=self.fetch(c))
 def test_offline(self):
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):
   with self.assertRaisesRegex(RuntimeError,'unavailable'):admit(True,fetch=lambda _:None)
 def test_adapter_checks_before_provider_request(self):
  from model_adapter import ResponsesAdapter,AIUnavailable
  a=ResponsesAdapter.__new__(ResponsesAdapter)
  with patch.dict(os.environ,{'CONTENT_OS_CONTROL_GATE':'required'}),patch('cloud_control_gate.admit',side_effect=RuntimeError('cloud_control_paused')):
   with self.assertRaisesRegex(AIUnavailable,'cloud_control_paused'):a._request('unchanged','unchanged',{},[])
if __name__=='__main__':unittest.main()
