import json
import os
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from fixtures import init_mock
from model_adapter import ResponsesAdapter, AIUnavailable
from upstream_errors import SupplierUpstreamError, classify_id_mismatch
from ai_guardrails import GuardBlocked


class UpstreamTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.app=init_mock(Path(self.tmp.name)/'test',count=2)
        self.app.environment='production'
        self.app.ai_call_options={'manual_override':True,'trigger_source':'manual'}
        self.env=patch.dict(os.environ,{'AI_PROVIDER':'openai_compatible','AI_BASE_URL':'https://example.invalid/v1',
            'MODEL_FAST':'fast','MODEL_MAIN':'main','MODEL_REASONING':'reasoning'},clear=True)
        self.env.start()
        self.config={'daily_cost':5,'weekly_cost':5,'maximum_attempts':1,'primary_only':True,
            'daily_tokens':600000,'weekly_tokens':600000,'supplier_enforced_total_usd':5,
            'unknown_price_policy':'user_authorized_token_frequency_supplier_cap'}
        (self.app.root/'ai_config.json').write_text(json.dumps(self.config))
        self.now=datetime.now(timezone.utc);self.calls=[];self.sleeps=[]
    def tearDown(self):
        self.env.stop();self.app.close();self.tmp.cleanup()
    def invoke(self,fn):
        def tracked(*args):self.calls.append(args[0]);return fn()
        return ResponsesAdapter(self.app,transport=tracked,sleeper=self.sleeps.append).call('editor','main',{},self.now,'JSON')
    def test_two_retries_only_same_model(self):
        def fail():raise SupplierUpstreamError()
        with self.assertRaisesRegex(AIUnavailable,'upstream_error'):self.invoke(fail)
        self.assertEqual(self.calls,['main']*3);self.assertEqual(self.sleeps,[1,2])
        self.assertEqual([r[0] for r in self.app.db.execute('SELECT error_code FROM ai_calls')],['upstream_error']*3)
    def test_success_after_retry(self):
        def respond():
            if len(self.calls)==1:return {'status':'failed','error':{'code':'upstream_error'}}
            return {'status':'completed','usage':{'input_tokens':1,'output_tokens':1},'output':[{'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}
        self.assertTrue(self.invoke(respond)[0]['ok']);self.assertEqual(len(self.calls),2)
    def test_usd_estimate_is_not_a_normal_admission_guard(self):
        self.config.update(daily_cost=0.01,weekly_cost=0.01)
        (self.app.root/'ai_config.json').write_text(json.dumps(self.config))
        def fail():raise SupplierUpstreamError()
        with self.assertRaisesRegex(AIUnavailable,'upstream_error'):self.invoke(fail)
        self.assertEqual(len(self.calls),3)
    def test_frequency_rechecked(self):
        self.app.ai_call_options={'manual_override':False,'trigger_source':'scheduler'}
        def fail():raise SupplierUpstreamError()
        windows='{"timezone":"Asia/Shanghai","daily":[{"weekdays":[1,2,3,4,5,6,7],"start":"00:00","end":"23:59"}]}'
        with patch.dict(os.environ,{'MAX_AI_CALLS_PER_HOUR':'1','AI_RUN_WINDOWS':windows}):
            with self.assertRaisesRegex(GuardBlocked,'rate_limit_hour'):self.invoke(fail)
        self.assertEqual(len(self.calls),1)
    def test_other_errors_not_retried(self):
        for error in (ValueError('bad json'),urllib.error.HTTPError('url',401,'',None,None),
                      urllib.error.HTTPError('url',403,'',None,None),urllib.error.HTTPError('url',400,'',None,None)):
            with self.subTest(error=type(error).__name__):
                before=len(self.calls)
                self.app.ai_call_options['force_regenerate']=True
                def fail():raise error
                try:self.invoke(fail)
                except (AIUnavailable,GuardBlocked):pass
                self.assertLessEqual(len(self.calls)-before,1)
        self.assertEqual(self.sleeps,[])
    def test_narrow_classifier(self):
        event={'type':'response.failed','response':{'id':'different','status':'failed','output':[],
              'error':{'code':'upstream_error','message':'Upstream request failed'}}}
        raw=('event: response.failed\ndata: '+json.dumps(event)+'\n\n').encode()
        self.assertTrue(classify_id_mismatch(raw,'text/event-stream',ValueError('sse_response_id_mismatch')))
        self.assertFalse(classify_id_mismatch(raw,'text/event-stream',ValueError('sse_sequence_invalid')))
        self.assertFalse(classify_id_mismatch(raw.replace(b'upstream_error',b'invalid_request_error'),'text/event-stream',ValueError('sse_response_id_mismatch')))


if __name__=='__main__':unittest.main()
