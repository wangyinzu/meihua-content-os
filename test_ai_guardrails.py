import json
import unittest
from datetime import datetime,timezone
from unittest.mock import patch
from test_ai import AITests,response
from model_adapter import AIUnavailable
from ai_guardrails import in_window,GuardBlocked


class GuardTests(AITests):
    # Reuse fixture only; inherited adapter tests remain in their original suite.
    def setUp(self):
        super().setUp();self.app.environment='production'
        self.app.ai_call_options={'manual_override':True,'trigger_source':'manual','content_id':'test-content'}
        (self.root/'ai_config.json').write_text(json.dumps({'daily_cost':5,'weekly_cost':5,'maximum_attempts':1,
          'primary_only':True,'supplier_enforced_total_usd':5,'unknown_price_policy':'user_authorized_token_frequency_supplier_cap'}))
    def test_window_closed(self):
        self.app.ai_call_options={}
        with self.assertRaisesRegex(AIUnavailable,'outside_run_window'):self.adapter().call('screen','fast',{},self.now,'JSON')
    def test_unknown_task(self):
        with self.assertRaisesRegex(AIUnavailable,'task_not_allowlisted'):self.adapter().call('healthcheck','fast',{},self.now,'JSON')
    def test_reuse(self):
        calls=[];a=self.adapter(lambda *x:(calls.append(1) or response({'ok':True})))
        first=a.call('screen','fast',{},self.now,'JSON')
        self.assertEqual(first,a.call('screen','fast',{},self.now,'JSON'));self.assertEqual(len(calls),1)
    def test_transient_resume_is_bounded_per_run_and_keeps_successful_history_cache(self):
        import urllib.error
        from nine_image_ai import resume_call
        calls=[];healthy=False
        def transport(*args):
            calls.append(1)
            if not healthy:raise urllib.error.HTTPError('https://example.invalid/v1',429,'rate limited',None,None)
            return response({'ok':True})
        adapter=self.adapter(transport);self.app.ai_run_id='old-run'
        for _ in range(3):
            with self.assertRaisesRegex(AIUnavailable,'http_429'):
                adapter.call('screen','fast',{},self.now,'JSON',force_regenerate=True)
        self.app.ai_run_id='retry-run'
        for _ in range(3):
            with self.assertRaisesRegex(AIUnavailable,'http_429'):
                resume_call(adapter,'screen','fast',{},self.now,'JSON')
        with self.assertRaisesRegex(AIUnavailable,'transient_resume_attempts_exhausted'):
            resume_call(adapter,'screen','fast',{},self.now,'JSON')
        self.assertEqual(len(calls),6)
        healthy=True;self.app.ai_run_id='healthy-run'
        result=resume_call(adapter,'screen','fast',{},self.now,'JSON')
        self.assertTrue(result[0]['ok']);self.assertEqual(len(calls),7)
        self.app.ai_run_id='later-run'
        self.assertEqual(resume_call(adapter,'screen','fast',{},self.now,'JSON'),result)
        self.assertEqual(len(calls),7)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM ai_calls').fetchone()[0],7)
    def test_input_guard(self):
        with self.assertRaisesRegex(AIUnavailable,'input_token_limit'):self.adapter().call('screen','fast',{'x':'a'*31000},self.now,'JSON')
    def test_output_tier(self):
        a=self.adapter();a.call('screen','fast',{},self.now,'JSON');self.assertEqual(a.config['max_output_tokens'],2000)
    def test_derived_alias_token_cap_applies_to_production_task(self):
        a=self.adapter();a.config['per_call_token_caps']={'editor':1}
        with self.assertRaisesRegex(AIUnavailable,'token_budget_per_call'):
            a.call('editor','main',{},self.now,'JSON')
    def test_reasoning_not_for_simple_task(self):
        with self.assertRaisesRegex(AIUnavailable,'reasoning_task'):self.adapter().call('screen','reasoning',{},self.now,'JSON')
    def test_hourly_guard(self):
        a=self.adapter();a.app.ai_call_options={'manual_override':False,'trigger_source':'scheduler'}
        windows=json.dumps({'timezone':'Asia/Shanghai','daily':[{'weekdays':[1,2,3,4,5,6,7],'start':'00:00','end':'23:59'}]})
        with patch.dict('os.environ',{'MAX_AI_CALLS_PER_HOUR':'1','AI_RUN_WINDOWS':windows}):
            a.call('screen','fast',{},self.now,'JSON')
            with self.assertRaisesRegex(GuardBlocked,'rate_limit_hour'):a.call('screen','fast',{'version':2},self.now,'JSON')
    def test_reasoning_usage_latency(self):
        def reply(*a):
            r=response({'ok':True});r['usage']['output_tokens_details']={'reasoning_tokens':12};return r
        self.adapter(reply).call('screen','fast',{},self.now,'JSON')
        row=self.app.db.execute('SELECT * FROM ai_call_details').fetchone()
        self.assertEqual(row['reasoning_tokens'],12);self.assertGreaterEqual(row['latency_ms'],0)
    def test_time_zone_and_independent_weekly(self):
        w={'timezone':'Asia/Shanghai','daily':[{'weekdays':[3],'start':'08:00','end':'09:00'}]}
        t=datetime(2026,9,16,0,30,tzinfo=timezone.utc)
        self.assertTrue(in_window(t,'topic_ranking',w));self.assertFalse(in_window(t,'weekly_review',w))


# Prevent unittest from copying the legacy test cases onto the production fixture.
for name in list(AITests.__dict__):
    if name.startswith('test_') and name not in GuardTests.__dict__:setattr(GuardTests,name,None)
del AITests

if __name__=='__main__':unittest.main()
