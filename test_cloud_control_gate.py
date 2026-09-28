import unittest,os,json,base64
from unittest.mock import patch
from cloud_control_gate import admit
from cloud_weekly_gate import update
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
 def test_owner_request_can_authorize_one_manual_run(self):
  c={'version':1,'paused':False,'ai_enabled':True,'autonomous_operation':False,'publishing_disabled':True,'pending_owner_operation':{'kind':'recover_weekly','request_id':'req-1','actor':'owner'}}
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true','MEIHUA_OWNER_REQUEST_ID':'req-1'}):self.assertTrue(admit(ai=True,autonomous=True,fetch=self.fetch(c)))
 def test_owner_request_must_match(self):
  c={'version':1,'paused':False,'ai_enabled':True,'autonomous_operation':False,'publishing_disabled':True,'pending_owner_operation':{'kind':'recover_weekly','request_id':'req-1','actor':'owner'}}
  with patch.dict(os.environ,{'GITHUB_ACTIONS':'true','MEIHUA_OWNER_REQUEST_ID':'other'}):
   with self.assertRaisesRegex(RuntimeError,'autonomy_disabled'):admit(ai=True,autonomous=True,fetch=self.fetch(c))
 def test_manual_owner_request_can_open_run_owned_gate(self):
  state={'paused':False,'ai_enabled':False,'autonomous_operation':False,'publishing_disabled':True,'pending_owner_operation':{'kind':'manual_weekly','request_id':'req-1','actor':'owner'}}
  item={'sha':'sha-1','content':base64.b64encode(json.dumps(state).encode()).decode()}
  with patch('cloud_weekly_gate.api',side_effect=[item,{}]) as api,patch('cloud_weekly_gate.sync_durable_gate',return_value='durable-sha'):
   result=update('on','run-1',owner_request_id='req-1')
  payload=api.call_args_list[1].args[2];saved=json.loads(base64.b64decode(payload['content']))
  self.assertTrue(result['changed']);self.assertTrue(saved['ai_enabled']);self.assertEqual(saved['weekly_gate']['run_id'],'run-1')
 def test_manual_gate_rejects_mismatched_owner_request(self):
  state={'paused':False,'ai_enabled':False,'autonomous_operation':False,'publishing_disabled':True,'pending_owner_operation':{'kind':'manual_weekly','request_id':'req-1','actor':'owner'}}
  item={'sha':'sha-1','content':base64.b64encode(json.dumps(state).encode()).decode()}
  with patch('cloud_weekly_gate.api',return_value=item) as api,patch('cloud_weekly_gate.sync_durable_gate') as sync:
   with self.assertRaisesRegex(RuntimeError,'weekly_gate_refused'):update('on','run-1',owner_request_id='other')
  self.assertEqual(api.call_count,1);sync.assert_not_called()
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
