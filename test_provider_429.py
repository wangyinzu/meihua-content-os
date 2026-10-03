import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from test_ai import AITests,response
from model_adapter import ResponsesAdapter,AIUnavailable,classify_429,http_error_detail
from ai_guardrails import GuardBlocked


class Provider429Tests(AITests):
    def setUp(self):
        super().setUp();self.app.environment='production';self.app.ai_run_id='run-current'
        self.app.ai_call_options={'manual_override':True,'trigger_source':'manual','content_id':'test-content'}
        (self.root/'ai_config.json').write_text(json.dumps({'maximum_attempts':1,'primary_only':True,
            'daily_tokens':1000000,'weekly_tokens':1000000,'per_run_tokens':1000000}))

    def error(self,code='rate_limit_exceeded',message='Requests per minute reached',headers=None):
        body={'error':{'code':code,'type':'rate_limit_error','message':message,'api_key':'SENSITIVE_TEST_KEY'},
              'request':'DO_NOT_STORE'}
        return urllib.error.HTTPError('https://example.invalid',429,'limited',headers or {},io.BytesIO(json.dumps(body).encode()))

    def test_transient_429_retries_same_model_with_bounded_backoff_and_durable_evidence(self):
        calls=[];delays=[]
        def transport(model,*args):
            calls.append(model)
            if len(calls)<=2:raise self.error(message='Requests per minute reached SENSITIVE_TEST_KEY Bearer private-value',
                headers={'Retry-After':'15','X-RateLimit-Limit-Requests':'20','X-RateLimit-Remaining-Requests':'0','Authorization':'must-not-store'})
            return response({'ok':True})
        with patch.dict('os.environ',{'MODEL_FAST_FALLBACK':'fallback-must-not-be-used'}):
            adapter=ResponsesAdapter(self.app,transport=transport,sleeper=delays.append)
            result,ids=adapter.call('screen','fast',{},self.now,'JSON')
        self.assertTrue(result['ok']);self.assertEqual(len(ids),3)
        self.assertEqual(calls,['test-fast']*3);self.assertEqual(delays,[15,20])
        errors=[json.loads(r[0]) for r in self.app.db.execute('SELECT error_detail FROM ai_call_details WHERE error_detail IS NOT NULL')]
        self.assertEqual([e['attempts_current_run'] for e in errors],[1,2])
        self.assertEqual(errors[0]['classification']['kind'],'rpm')
        self.assertEqual(errors[0]['rate_limit_headers']['x-ratelimit-limit-requests'],'20')
        self.assertNotIn('authorization',errors[0]['rate_limit_headers'])
        self.assertNotIn('SENSITIVE_TEST_KEY',str(errors));self.assertNotIn('private-value',str(errors));self.assertNotIn('DO_NOT_STORE',str(errors))
        self.assertEqual(errors[0]['body']['request'],'[omitted]')
        self.assertEqual(errors[0]['request']['current_process_concurrency'],1)
        self.assertGreater(errors[0]['request']['estimated_input_tokens'],0)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM ai_calls WHERE state="failed" AND reserved_cost IS NOT NULL').fetchone()[0],0)

    def test_rate_retry_then_timeout_returns_to_existing_fallback(self):
        calls=[];delays=[]
        def transport(model,*args):
            calls.append(model)
            if len(calls)==1:raise self.error()
            if len(calls)==2:raise TimeoutError()
            return response({'ok':True})
        with patch.dict('os.environ',{'MODEL_FAST_FALLBACK':'test-fallback'}):
            adapter=ResponsesAdapter(self.app,transport=transport,sleeper=delays.append)
            adapter.config.update(primary_only=False,maximum_attempts=3)
            result,ids=adapter.call('screen','fast',{},self.now,'JSON')
        self.assertTrue(result['ok']);self.assertEqual(len(ids),3)
        self.assertEqual(calls,['test-fast','test-fast','test-fallback']);self.assertEqual(delays,[10,2])

    def test_retry_history_is_scoped_to_run_and_success_cache_remains_reusable(self):
        from nine_image_ai import resume_call
        calls=[];healthy=False
        def transport(*args):
            calls.append(1)
            if not healthy:raise self.error()
            return response({'ok':True})
        adapter=ResponsesAdapter(self.app,transport=transport,sleeper=lambda _:None)
        for run in ('old-run','new-run'):
            self.app.ai_run_id=run
            with self.assertRaisesRegex(AIUnavailable,'http_429'):resume_call(adapter,'screen','fast',{},self.now,'JSON')
            with self.assertRaisesRegex(AIUnavailable,'transient_resume_attempts_exhausted'):resume_call(adapter,'screen','fast',{},self.now,'JSON')
        self.assertEqual(len(calls),6)
        with self.assertRaisesRegex(AIUnavailable,'transient_resume_attempts_exhausted'):
            adapter.call('screen','fast',{},self.now,'JSON',force_regenerate=True)
        self.assertEqual(len(calls),6)
        healthy=True;self.app.ai_run_id='healthy-run'
        result=resume_call(adapter,'screen','fast',{},self.now,'JSON')
        self.app.ai_run_id='later-run';self.assertEqual(resume_call(adapter,'screen','fast',{},self.now,'JSON'),result)
        self.assertEqual(len(calls),7)

    def test_hard_quota_is_not_retried(self):
        delays=[];calls=[]
        def transport(*args):calls.append(1);raise self.error(code='insufficient_quota',message='Check billing')
        adapter=ResponsesAdapter(self.app,transport=transport,sleeper=delays.append)
        with self.assertRaisesRegex(AIUnavailable,'provider_hard_quota:insufficient_quota'):adapter.call('screen','fast',{},self.now,'JSON')
        self.assertEqual((len(calls),delays),(1,[]))
        error=json.loads(self.app.db.execute('SELECT error_detail FROM ai_call_details').fetchone()[0])
        self.assertEqual(error['classification']['kind'],'hard_quota');self.assertEqual(error['retry_stop_reason'],'hard_quota')
        from nine_image_ai import resume_call
        self.app.ai_run_id='later-run'
        with self.assertRaisesRegex(AIUnavailable,'provider_hard_quota:insufficient_quota'):
            resume_call(adapter,'screen','fast',{},self.now,'JSON')
        self.assertEqual(len(calls),1)

    def test_retry_after_safety_limit_stops_without_early_retry(self):
        calls=[];delays=[]
        def transport(*args):calls.append(1);raise self.error(headers={'Retry-After':'121'})
        adapter=ResponsesAdapter(self.app,transport=transport,sleeper=delays.append)
        with self.assertRaisesRegex(AIUnavailable,'http_429'):adapter.call('screen','fast',{},self.now,'JSON')
        self.assertEqual((len(calls),delays),(1,[]))
        error=json.loads(self.app.db.execute('SELECT error_detail FROM ai_call_details').fetchone()[0])
        self.assertEqual(error['retry_stop_reason'],'retry_after_exceeds_safety_limit')
        from nine_image_ai import resume_call
        self.app.ai_run_id='new-run'
        with self.assertRaisesRegex(AIUnavailable,'provider_retry_wait_limit'):
            resume_call(adapter,'screen','fast',{},self.now,'JSON')
        self.assertEqual(len(calls),1)

    def test_retry_rechecks_existing_token_guard(self):
        calls=[]
        def transport(*args):calls.append(1);raise self.error()
        adapter=ResponsesAdapter(self.app,transport=transport,sleeper=lambda _:None);adapter.config['per_run_tokens']=3000
        with self.assertRaisesRegex(GuardBlocked,'token_budget_run'):adapter.call('screen','fast',{},self.now,'JSON')
        self.assertEqual(len(calls),1)

    def test_explicit_provider_limit_evidence_without_invented_global_limits(self):
        for message,kind in [('Tokens per minute reached','tpm'),('concurrency exceeded','concurrency'),('model_limit','model_limit')]:
            self.assertEqual(classify_429({'message':message})['kind'],kind)
        self.assertEqual(classify_429({'rate_limit_headers':{'x-ratelimit-remaining-tokens':'0'}})['kind'],'tpm')
        self.assertEqual(classify_429({'code':'rate_limit_exceeded'})['kind'],'rate_limit_unknown')
        self.assertEqual(classify_429({'code':'quota_exceeded'})['kind'],'rate_limit_unknown')
        detail=http_error_detail(self.error(headers={'retry-after-ms':'60000'}))
        self.assertEqual(detail['retry_after_seconds'],60)
        self.assertEqual(detail['rate_limit_headers']['retry-after-ms'],'60000')
        from model_adapter import redact_error
        self.assertEqual(redact_error({'input_tokens':50,'required_tokens':75,'token':'private','access_token':'private'}),
                         {'input_tokens':50,'required_tokens':75,'token':'[redacted]','access_token':'[redacted]'})

    def test_one_request_smoke_limit_is_preserved(self):
        calls=[]
        self.app.environment='test_smoke'
        def transport(*args):calls.append(1);raise self.error()
        adapter=ResponsesAdapter(self.app,transport=transport,sleeper=lambda _:None)
        with self.assertRaisesRegex(AIUnavailable,'http_429'):adapter.call('screen','fast',{},self.now,'JSON')
        self.assertEqual(len(calls),1)


for name in list(AITests.__dict__):
    if name.startswith('test_') and name not in Provider429Tests.__dict__:setattr(Provider429Tests,name,None)
del AITests

if __name__=='__main__':unittest.main()
