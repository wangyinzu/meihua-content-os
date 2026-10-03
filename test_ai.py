import copy
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from fixtures import init_mock
from content_os import dump,digest
from model_adapter import ResponsesAdapter,MockModelAdapter,AIUnavailable,AIBudgetExceeded,usage
from ai_decision import run,context,validate_editor,decision_valid,copy_opening


ENV={'AI_PROVIDER':'openai_compatible','AI_BASE_URL':'https://example.invalid/v1','AI_API_KEY':'SENSITIVE_TEST_KEY',
     'MODEL_FAST':'test-fast','MODEL_MAIN':'test-main','MODEL_REASONING':'test-reasoning'}


def response(value,status='completed',tokens=True):
    return {'status':status,'usage':{'input_tokens':20,'output_tokens':30} if tokens else {},
            'output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(value)}]}]}


class AITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'sandbox'
        self.app=init_mock(self.root,count=2);self.now=datetime(2026,9,16,tzinfo=timezone.utc)
        self.env=patch.dict(os.environ,ENV,clear=True);self.env.start()
    def tearDown(self):self.env.stop();self.app.close();self.tmp.cleanup()
    def adapter(self,fn=None):return ResponsesAdapter(self.app,transport=fn or (lambda *args:response({'ok':True})),sleeper=lambda _:None)
    def test_usage_and_model_task(self):
        a=self.adapter();value,ids=a.call('screen','fast',{},self.now,'Return JSON')
        self.assertTrue(value['ok']);r=usage(self.app,self.now)['day']['groups'][0]
        self.assertEqual(r['input_tokens'],20);self.assertEqual(r['model'],'test-fast');self.assertEqual(r['task'],'screen')
        self.assertIsNone(r['known_cost'])
    def test_luna_model_and_explicit_responses_effort(self):
        (self.root/'ai_config.json').write_text(json.dumps({'reasoning_effort':{'fast':'low','main':'low'}}))
        seen=[]
        def transport(model,*args):
            seen.append((model,adapter.request_reasoning_effort))
            return response({'ok':True})
        with patch.dict(os.environ,{'MODEL_FAST':'gpt-6-luna','MODEL_MAIN':'gpt-6-luna','AI_REASONING_EFFORT_FAST':'medium','AI_REASONING_EFFORT_MAIN':'medium'}):
            adapter=ResponsesAdapter(self.app,transport=transport,sleeper=lambda _:None)
            adapter.call('screen','fast',{},self.now,'JSON')
            adapter.call('editor','main',{},self.now,'JSON')
        self.assertEqual(seen,[('gpt-6-luna','medium'),('gpt-6-luna','medium')])
    def test_price_calculation(self):
        (self.root/'ai_config.json').write_text(json.dumps({'prices_per_million':{'test-main':{'input':1,'output':2}}}))
        self.adapter().call('editor','main',{},self.now,'JSON')
        self.assertAlmostEqual(usage(self.app,self.now)['day']['groups'][0]['known_cost'],.00008)
    def test_per_call_token_guard(self):
        a=self.adapter();a.config.update(daily_tokens=1,weekly_tokens=10000,per_run_tokens=10000)
        with self.assertRaises(AIBudgetExceeded):a.call('editor','main',{},self.now,'JSON')
        a.config['daily_tokens']=10000
        self.assertTrue(a.call('review','main',{},self.now,'JSON',critical=True)[0]['ok'])
    def test_review_preparation_prompt_uses_only_the_two_allowed_dimensions(self):
        from live_ai_dry_run import preparation_instruction
        from nine_image_ai import REVIEW_INSTRUCTION
        self.assertEqual(preparation_instruction('review','legacy broad review rules'),REVIEW_INSTRUCTION)
        self.assertIn('image_text_mismatch',REVIEW_INSTRUCTION)
        self.assertIn('content_quality',REVIEW_INSTRUCTION)
        self.assertNotIn('verify every factual claim',REVIEW_INSTRUCTION)
    def test_unknown_usd_cost_does_not_block_token_admission(self):
        a=self.adapter();a.config['daily_cost']=1
        a.call('review','main',{},self.now,'JSON',critical=True)
        row=self.app.db.execute('SELECT cost,budget_cost,reserved_cost FROM ai_calls').fetchone()
        self.assertIsNone(row['cost']);self.assertIsNone(row['budget_cost']);self.assertIsNone(row['reserved_cost'])
    def test_bounded_failure_and_fallback(self):
        calls=[]
        def fail(model,*args):calls.append(model);raise TimeoutError('SENSITIVE_TEST_KEY')
        with patch.dict(os.environ,{'MODEL_MAIN_FALLBACK':'backup-model'}):
            with self.assertRaises(AIUnavailable) as caught:self.adapter(fail).call('editor','main',{},self.now,'JSON')
        self.assertEqual(caught.exception.cause_type,'TimeoutError')
        self.assertEqual(calls,['test-main','backup-model'])
        self.assertNotIn('SENSITIVE',str([dict(r) for r in self.app.db.execute('SELECT * FROM ai_calls')]))
        self.assertGreater(usage(self.app,self.now)['day']['budget_tokens'],0)
    def test_auth_error_no_retry(self):
        calls=[]
        def fail(*args):calls.append(1);raise urllib.error.HTTPError('url',401,'secret',None,None)
        with self.assertRaises(AIUnavailable):self.adapter(fail).call('editor','main',{},self.now,'JSON')
        self.assertEqual(len(calls),1)
    def test_http_failure_records_only_redacted_error_fields(self):
        body={'error':{'code':'rate_limit_exceeded','type':'requests','message':'SENSITIVE_TEST_KEY Bearer private-value'},'request':'DO_NOT_STORE'}
        def fail(*args):raise urllib.error.HTTPError('url',429,'secret',{'Retry-After':'30'},io.BytesIO(json.dumps(body).encode()))
        adapter=self.adapter(fail);adapter.config['maximum_attempts']=1
        with self.assertRaisesRegex(AIUnavailable,'http_429'):adapter.call('editor','main',{},self.now,'JSON')
        detail=json.loads(self.app.db.execute('SELECT error_detail FROM ai_call_details').fetchone()[0])
        self.assertEqual({k:detail[k] for k in ('http_status','code','type','message','retry_after_seconds')},
                         {'http_status':429,'code':'rate_limit_exceeded','type':'requests','message':'[redacted] [redacted]','retry_after_seconds':30})
        self.assertNotIn('DO_NOT_STORE',str(detail))
    def test_http_failure_without_json_still_records_status(self):
        def fail(*args):raise urllib.error.HTTPError('url',503,'secret',{},io.BytesIO(b'<html>not JSON</html>'))
        adapter=self.adapter(fail);adapter.config['maximum_attempts']=1
        with self.assertRaisesRegex(AIUnavailable,'http_503'):adapter.call('editor','main',{},self.now,'JSON')
        self.assertEqual(json.loads(self.app.db.execute('SELECT error_detail FROM ai_call_details').fetchone()[0]),{'http_status':503})
    def test_incomplete_refusal_blocks(self):
        with self.assertRaises(AIUnavailable):self.adapter(lambda *a:response({},'incomplete')).call('editor','main',{},self.now,'JSON')
    def test_secret_echo_rejected(self):
        with self.assertRaises(AIUnavailable):self.adapter(lambda *a:response({'x':'SENSITIVE_TEST_KEY'})).call('editor','main',{},self.now,'JSON')
    def test_daily_mock_decision_and_repeat(self):
        first=run(self.app,self.now)
        self.assertEqual(first['state'],'completed',first)
        self.assertEqual(run(self.app,self.now)['state'],'already_attempted')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM ai_decisions').fetchone()[0],1)
        self.assertEqual(self.app.review(self.app.generate('villa-dr'),'douyin')['rights_status'],'rights_pending')
    def test_initial_templates_are_not_recent_production_copy(self):
        data=context(self.app)
        self.assertGreater(self.app.db.execute('SELECT COUNT(*) FROM revisions').fetchone()[0],0)
        self.assertEqual(data['recent_copy_openings'],[])
        result,_=MockModelAdapter(self.app).call('editor','main',data,self.now,'JSON')
        validate_editor(result,data)
    def test_final_copy_validator_still_rejects_repeated_generic_and_internal_copy(self):
        data=context(self.app)
        result,_=MockModelAdapter(self.app).call('editor','main',data,self.now,'JSON')
        for body,reason in [('这组图片展示了空间。','generic_copy_opening'),
                            ('公开来源标题：项目','internal_source_language_in_final_copy')]:
            with self.subTest(reason=reason):
                invalid=copy.deepcopy(result);invalid['platforms']['douyin']['body']=body
                with self.assertRaisesRegex(AIUnavailable,reason):validate_editor(invalid,data)
        history=dict(data,recent_copy_openings=[copy_opening(result['platforms']['douyin']['body'])])
        with self.assertRaisesRegex(AIUnavailable,'repeated_copy_opening'):validate_editor(result,history)
    def test_confirmed_mock_publish_history_still_blocks_repeated_opening(self):
        data=context(self.app)
        result,_=MockModelAdapter(self.app).call('editor','main',data,self.now,'JSON')
        self.app.prepare(self.now)
        self.app.publish_due(self.now+timedelta(days=16))
        self.assertGreater(self.app.db.execute('SELECT COUNT(*) FROM publish_jobs WHERE state="published"').fetchone()[0],0)
        history=context(self.app)['recent_copy_openings']
        self.assertIn(copy_opening(result['platforms']['douyin']['body']),history)
        with self.assertRaisesRegex(AIUnavailable,'repeated_copy_opening'):
            validate_editor(result,dict(data,recent_copy_openings=history))
    def test_copy_opening_splits_english_sentence_without_splitting_decimals(self):
        self.assertEqual(copy_opening('A frame spans 3.5 metres. Later details.'),'aframespans3.5metres')
        self.assertEqual(copy_opening('The measurement is 3.5. Later details.'),'themeasurementis3.5')
    def test_same_english_opening_blocks_different_later_sentences(self):
        data=context(self.app)
        result,_=MockModelAdapter(self.app).call('editor','main',data,self.now,'JSON')
        result['platforms']['douyin']['body']='Light crosses the wall. A new ending.'
        history=dict(data,recent_copy_openings=[copy_opening('Light crosses the wall. An old ending.')])
        with self.assertRaisesRegex(AIUnavailable,'repeated_copy_opening'):validate_editor(result,history)
    def test_long_history_opening_is_rejected_after_readable_examples_are_bounded(self):
        data=context(self.app)
        result,_=MockModelAdapter(self.app).call('editor','main',data,self.now,'JSON')
        body='Stone surfaces '+('a'*6500)+'. An old ending.'
        opening=copy_opening(body)
        record={'id':'production:history','kind':'production_quality','content_id':'history',
                'project_id':'history-project','source_url':'mock://history','features':{},
                'visual_package':{},'visual_features':{},'review':{},'independent_review':None,
                'failures':[],'market_feedback':False,
                'copies':{'douyin':{'title':'History','body':body,'opening':opening}}}
        with self.app.db:
            self.app.db.execute('INSERT INTO content_memory VALUES(?,?,?,?)',
                                (record['id'],self.app.environment,dump(record),self.now.isoformat()))
        history=context(self.app)
        self.assertNotIn(opening,history['recent_copy_openings'])
        self.assertIn(digest(opening),history['recent_copy_opening_hashes'])
        self.assertEqual(json.loads(self.app.db.execute('SELECT data FROM content_memory WHERE id=?',
                                                       (record['id'],)).fetchone()[0])['copies']['douyin']['body'],body)
        result['platforms']['douyin']['body']='Stone surfaces '+('a'*6500)+'. A new ending.'
        with self.assertRaisesRegex(AIUnavailable,'repeated_copy_opening'):validate_editor(result,history)
    def test_weekly_monthly_mock(self):
        self.assertEqual(run(self.app,self.now,task='weekly')['state'],'completed')
        self.assertEqual(run(self.app,self.now,task='monthly')['state'],'completed')
    def test_production_no_key_no_fallback(self):
        self.app.environment='production'
        with patch.dict(os.environ,{'AI_API_KEY':''}):r=run(self.app,self.now)
        self.assertEqual(r['reason'],'pending_ai_credentials')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM ai_calls').fetchone()[0],0)
        with self.assertRaises(AIUnavailable):MockModelAdapter(self.app)
    def test_blocked_project_not_eligible(self):
        c=context(self.app)
        self.assertNotIn('villa-dr',[p['id'] for p in c['eligible_projects']])
        self.assertIn('villa-dr',[p['id'] for p in c['blocked_projects']])
    def test_invalid_ai_cannot_choose_rights_blocked_project(self):
        with self.assertRaises(AIUnavailable):validate_editor({'selected_project':'villa-dr','reason':'x','risks':[],'confidence':1},context(self.app))
    def test_mock_decision_never_satisfies_production_gate(self):
        run(self.app,self.now);self.app.environment='production'
        self.assertFalse(decision_valid(self.app,'MH-MOCK-01','douyin'))
    def test_real_transport_request_shape(self):
        (self.root/'ai_config.json').write_text(json.dumps({'reasoning_effort':{'main':'medium'}}))
        class Reply:
            headers={"Content-Type":"application/json"}
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def read(self,n):return json.dumps(response({'ok':True})).encode()
        class Opener:
            def open(inner,req,timeout):
                self.assertEqual(req.full_url,'https://example.invalid/v1/responses')
                data=json.loads(req.data)
                self.assertEqual(data['reasoning'],{'effort':'medium'})
                self.assertFalse(data['store']);self.assertEqual(data['model'],'test-main')
                self.assertEqual(data['input'][0]['content'][0]['text'],'Return one JSON object.\n{}')
                self.assertEqual(data['input'][0]['content'][1]['type'],'input_image')
                self.assertEqual(timeout,180)
                return Reply()
        with patch.dict(os.environ,{'AI_REQUEST_TIMEOUT_SECONDS':'180'}), patch('urllib.request.build_opener',return_value=Opener()), patch('ssl.create_default_context'):
            a=ResponsesAdapter(self.app)
            self.assertEqual(a.config['timeout_seconds'],180)
            self.assertTrue(a.call('vision','main',{},self.now,'JSON',[{'type':'input_image','image_url':'data:image/png;base64,AA=='}])[0]['ok'])
    def test_request_timeout_hard_cap(self):
        with patch.dict(os.environ,{'AI_REQUEST_TIMEOUT_SECONDS':'181'}):
            with self.assertRaisesRegex(AIUnavailable,'invalid_ai_limits'):self.adapter()
    def test_no_http_or_credential_in_url(self):
        for base in ('http://example.invalid/v1','https://user:pass@example.invalid/v1','https://example.invalid/v1?token=x'):
            with patch.dict(os.environ,{'AI_BASE_URL':base}):
                with self.assertRaises(AIUnavailable):ResponsesAdapter(self.app).call('editor','main',{},self.now,'JSON')
    def test_missing_usage_is_not_zero(self):
        self.adapter(lambda *a:response({'ok':True},tokens=False)).call('editor','main',{},self.now,'JSON')
        stat=usage(self.app,self.now)['day'];self.assertGreater(stat['budget_tokens'],0)
        self.assertIsNone(stat['groups'][0]['input_tokens'])
    def test_manual_retry_bound(self):
        self.app.environment='production'
        with patch.dict(os.environ,{'AI_API_KEY':''}):
            run(self.app,self.now)
            run(self.app,self.now,retry=True);run(self.app,self.now,retry=True)
            with self.assertRaises(AIUnavailable):run(self.app,self.now,retry=True)


if __name__=='__main__':unittest.main()
