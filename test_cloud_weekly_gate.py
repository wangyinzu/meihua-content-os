import base64,copy,hashlib,json,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from cloud_weekly_gate import api,cleanup,read_control,sync_durable_gate,update
from persistence import encoded,validate

def item(state,sha='control-sha'):
    return {'sha':sha,'content':base64.b64encode(encoded(state)).decode()}
def state(owner=None,enabled=False):
    value={'ai_enabled':enabled,'publishing_disabled':True,'paused':False,'autonomous_operation':True}
    if owner:value['weekly_gate']={'run_id':owner}
    return value
def payload(marker):
    data={'live_ai':{'configs':{'config.json':{'ai_enabled':True,'publishing_disabled':True}},
                     'tables':[{'name':'weekly_slots','rows':[{'content_id':marker}]}]}}
    return {'format':'meihua-portable-v1','state':data,'sha256':hashlib.sha256(encoded(data)).hexdigest()}

class WeeklyGateTests(unittest.TestCase):
    def test_get_transient_failures_are_bounded(self):
        with patch('cloud_weekly_gate.api',side_effect=RuntimeError('weekly_gate_update_failed:http_503')) as call,patch('cloud_weekly_gate.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'http_503'):read_control()
        self.assertEqual(call.call_count,3)
    def test_get_auth_failure_is_not_retried(self):
        with patch('cloud_weekly_gate.api',side_effect=RuntimeError('weekly_gate_update_failed:http_403')) as call:
            with self.assertRaisesRegex(RuntimeError,'http_403'):read_control()
        self.assertEqual(call.call_count,1)
    def test_network_timeout_does_not_expose_command_or_headers(self):
        with patch('cloud_weekly_gate.subprocess.run',side_effect=subprocess.TimeoutExpired('SECRET_COMMAND',45)):
            with self.assertRaisesRegex(RuntimeError,'^weekly_gate_update_failed:network_timeout$'):api('contents/control-plane.json')
    def test_off_retries_get_and_put_then_preserves_latest_owner(self):
        calls=[RuntimeError('weekly_gate_update_failed:http_429'),item(state('1',True)),
               RuntimeError('weekly_gate_update_failed:http_502'),item(state('2',True))]
        with patch('cloud_weekly_gate.api',side_effect=calls) as call,patch('cloud_weekly_gate.time.sleep'),patch('cloud_weekly_gate.sync_durable_gate') as sync:
            result=update('off','1')
        self.assertEqual(result['reason'],'not_gate_owner');self.assertEqual(call.call_count,4);sync.assert_not_called()
    def test_partial_on_write_is_reconciled_without_opening_twice(self):
        calls=[item(state()),RuntimeError('weekly_gate_update_failed:network_timeout'),item(state('1',True))]
        with patch('cloud_weekly_gate.api',side_effect=calls) as call,patch('cloud_weekly_gate.time.sleep'),patch('cloud_weekly_gate.sync_durable_gate',return_value='data-sha') as sync:
            result=update('on','1')
        self.assertTrue(result['ai_enabled']);self.assertEqual(call.call_count,3);sync.assert_called_once_with('runtime',True,'1')
    def test_partial_on_durable_failure_closes_only_its_gate(self):
        calls=[item(state()),{},item(state('1',True)),{}]
        with patch('cloud_weekly_gate.api',side_effect=calls) as call,patch('cloud_weekly_gate.sync_durable_gate',side_effect=[RuntimeError('durable_state_commit_failed'),'closed-sha']) as sync:
            with self.assertRaisesRegex(RuntimeError,'durable_state_commit_failed'):update('on','1')
        closed=json.loads(base64.b64decode(call.call_args_list[-1].args[2]['content']))
        self.assertFalse(closed['ai_enabled']);self.assertNotIn('weekly_gate',closed)
        self.assertEqual([c.args[1] for c in sync.call_args_list],[True,False])
    def test_unknown_on_commit_after_last_timeout_still_attempts_owned_cleanup(self):
        calls=[]
        for _ in range(3):calls.extend([item(state()),RuntimeError('weekly_gate_update_failed:network_timeout')])
        calls.extend([item(state('1',True)),{}])
        with patch('cloud_weekly_gate.api',side_effect=calls) as call,patch('cloud_weekly_gate.time.sleep'),patch('cloud_weekly_gate.sync_durable_gate',return_value='closed-sha') as sync:
            with self.assertRaisesRegex(RuntimeError,'network_timeout'):update('on','1')
        closed=json.loads(base64.b64decode(call.call_args_list[-1].args[2]['content']))
        self.assertFalse(closed['ai_enabled']);sync.assert_called_once_with('runtime',False,'1')
    def test_durable_sync_uses_latest_blob_and_cas_without_exporting_stale_runtime(self):
        first=payload('first');latest=payload('new-content');saved=[];reads=0
        def request(path,method='GET',body=None):
            nonlocal reads
            if path.startswith('contents/control-plane.json'):return item(state())
            if method=='GET' and path.startswith('contents/business-state.json'):
                reads+=1;return {'sha':str(reads),'content':'','encoding':'none'}
            if path.startswith('git/blobs/'):return item(first if path.endswith('/1') else latest)
            saved.append(body)
            if len(saved)==1:raise RuntimeError('weekly_gate_update_failed:http_409')
            return {'commit':{'sha':'new-data-sha'}}
        with tempfile.TemporaryDirectory() as temp:
            local=Path(temp)/'live_ai'/'config.json';local.parent.mkdir()
            local.write_text(json.dumps({'ai_enabled':True,'publishing_disabled':True,'local_only':'stale'}))
            with patch('cloud_weekly_gate.api',side_effect=request),patch('cloud_weekly_gate.time.sleep'):
                result=sync_durable_gate(temp,False,'1')
            self.assertFalse(json.loads(local.read_text())['ai_enabled'])
        actual=validate(json.loads(base64.b64decode(saved[-1]['content'])))
        expected=copy.deepcopy(latest);expected['state']['live_ai']['configs']['config.json']['ai_enabled']=False
        expected['sha256']=hashlib.sha256(encoded(expected['state'])).hexdigest()
        self.assertEqual(actual,expected);self.assertEqual(saved[-1]['sha'],'2');self.assertEqual(result,'new-data-sha')
    def test_durable_sync_refuses_another_owner(self):
        with patch('cloud_weekly_gate.api',return_value=item(state('2',True))) as call:
            with self.assertRaisesRegex(RuntimeError,'owner_changed'):sync_durable_gate('unused',True,'1')
        self.assertEqual(call.call_count,1)
    def test_already_closed_gate_reconciles_durable_without_a_control_write(self):
        with patch('cloud_weekly_gate.api',return_value=item(state())) as call,patch('cloud_weekly_gate.sync_durable_gate',return_value='fixed-sha') as sync:
            result=update('off','1')
        self.assertFalse(result['changed']);self.assertEqual(call.call_count,1);sync.assert_called_once_with('runtime',False,'1')
    def test_cleanup_does_not_touch_another_or_active_run(self):
        with patch('cloud_weekly_gate.api',side_effect=[item(state('2',True)),{'status':'queued'}]) as call,patch('cloud_weekly_gate.update') as close:
            self.assertEqual(cleanup('1')['reason'],'gate_owner_still_active')
        self.assertEqual(call.call_count,2);close.assert_not_called()
        with patch('cloud_weekly_gate.api',side_effect=[item(state('1',True)),{'status':'in_progress'}]),patch('cloud_weekly_gate.update') as close:
            self.assertEqual(cleanup('1')['reason'],'gate_owner_still_active')
        close.assert_not_called()
    def test_cleanup_closes_an_earlier_completed_orphan_owner(self):
        with patch('cloud_weekly_gate.api',side_effect=[item(state('2',True)),{'status':'completed','conclusion':'failure'}]) as call,patch('cloud_weekly_gate.update',return_value={'changed':True}) as close:
            self.assertTrue(cleanup('3')['changed'])
        self.assertEqual(call.call_args_list[1].args[0],'actions/runs/2')
        close.assert_called_once_with('off','2','runtime')
    def test_cleanup_closes_cancelled_completed_owner_and_retries_status_read(self):
        calls=[item(state('1',True)),RuntimeError('weekly_gate_update_failed:http_503'),{'status':'completed','conclusion':'cancelled'}]
        with patch('cloud_weekly_gate.api',side_effect=calls),patch('cloud_weekly_gate.time.sleep'),patch('cloud_weekly_gate.update',return_value={'changed':True}) as close:
            self.assertTrue(cleanup('1')['changed'])
        close.assert_called_once_with('off','1','runtime')
    def test_cleanup_workflow_is_separate_from_in_run_projection(self):
        base=Path(__file__).parent/'.github/workflows'
        workflow=(base/'run-owned-gate-cleanup.yml').read_text()
        self.assertIn('types: [completed]',workflow);self.assertIn('group: meihua-content-os-state',workflow)
        self.assertIn('queue: max',workflow);self.assertIn('cloud_weekly_gate.py cleanup',workflow)
        self.assertNotIn('cloud_weekly_gate.py cleanup',(base/'control-center-projection.yml').read_text())

if __name__=='__main__':unittest.main()
