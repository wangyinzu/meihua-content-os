import unittest
from unittest.mock import patch
from datetime import datetime,timezone
from test_upstream_errors import UpstreamTests
from ai_guardrails import check_budget,GuardBlocked
from model_adapter import ResponsesAdapter,AIUnavailable,usage
from upstream_errors import SupplierUpstreamError


class BudgetResumeTests(UpstreamTests):
    def test_temporary_twenty_five_requires_explicit_flag(self):
        ResponsesAdapter(self.app)
        p={'now':self.now,'estimated_cost':1.5}
        cfg=dict(self.config,dry_run_total_cost=25,daily_cost=25,weekly_cost=25)
        with self.assertRaisesRegex(GuardBlocked,'invalid_dry_run_total_budget'):check_budget(self.app,p,cfg)
        with patch.dict('os.environ',{'NINE_IMAGE_PERIOD_BUDGET_25':'1'}):
            check_budget(self.app,p,cfg)
            with self.assertRaisesRegex(GuardBlocked,'invalid_dry_run_total_budget'):check_budget(self.app,p,dict(cfg,dry_run_total_cost=25.01))
    def test_six_project_budget_requires_exact_authorization(self):
        ResponsesAdapter(self.app)
        p={'now':self.now,'estimated_cost':1.5}
        cfg=dict(self.config,dry_run_total_cost=63,daily_cost=42,weekly_cost=63)
        with self.assertRaisesRegex(GuardBlocked,'invalid_dry_run_total_budget'):check_budget(self.app,p,cfg)
        with patch.dict('os.environ',{'SIX_PROJECT_PERIOD_BUDGET_63':'1'}):check_budget(self.app,p,cfg)
    def test_weekly_hundred_dollar_budget_requires_exact_authorization(self):
        ResponsesAdapter(self.app)
        p={'now':self.now,'estimated_cost':1.5}
        cfg=dict(self.config,dry_run_total_cost=100,daily_cost=100,weekly_cost=100)
        with self.assertRaisesRegex(GuardBlocked,'invalid_dry_run_total_budget'):check_budget(self.app,p,cfg)
        with patch.dict('os.environ',{'WEEKLY_PERIOD_BUDGET_100':'1'}):
            check_budget(self.app,p,cfg)
            with self.assertRaisesRegex(GuardBlocked,'invalid_dry_run_total_budget'):check_budget(self.app,p,dict(cfg,dry_run_total_cost=100.01))
    def test_budget_guard_logs_reason_cost_limit_and_run_call_delta(self):
        import json
        from datetime import timedelta
        from ai_guardrails import schema
        schema(self.app)
        ResponsesAdapter(self.app)
        self.app.weekly_ai_calls_at_start=1
        self.app.weekly_slot_context={'plan_id':'week-test','role':'primary','project_id':'project-test'}
        self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost) VALUES(?,?,?,?,?,?,?,?,?,?)',
            ('old',(self.now-timedelta(days=14)).isoformat(),'production','openai_compatible','main','editor','old','failed',1,100))
        self.app.db.commit()
        cfg=dict(self.config,dry_run_total_cost=100,daily_cost=100,weekly_cost=100)
        (self.app.root/'ai_config.json').write_text(json.dumps(cfg))
        with patch.dict('os.environ',{'WEEKLY_PERIOD_BUDGET_100':'1','GITHUB_RUN_ID':'run-test'}):
            with self.assertRaisesRegex(GuardBlocked,'budget_blocked_total'):
                ResponsesAdapter(self.app,transport=lambda *_:self.fail('provider must not be called')).call('editor','main',{},self.now,'JSON')
        row=self.app.db.execute('SELECT reason,context FROM ai_guard_events').fetchone()
        context=json.loads(row['context'])
        self.assertEqual(row['reason'],'budget_blocked_total')
        self.assertEqual((context['cumulative_cost_or_reservation'],context['budget_limit']), (100,100))
        self.assertEqual((context['unknown_cost_calls'],context['unaccounted_cost_calls']), (1,0))
        self.assertEqual((context['ai_calls_total'],context['ai_calls_delta']), (1,0))
        self.assertEqual(context['run_id'],'run-test');self.assertEqual(context['slot']['project_id'],'project-test')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM ai_calls').fetchone()[0],1)
    def test_provider_reported_cost_releases_reservation_only_after_settlement(self):
        def reply(*_):return {'status':'completed','usage':{'input_tokens':10,'output_tokens':5},'cost_usd':0.02,
            'output':[{'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}
        adapter=ResponsesAdapter(self.app,transport=reply)
        adapter.config['maximum_attempts']=1
        adapter.call('editor','main',{},self.now,'JSON')
        row=self.app.db.execute('SELECT cost,budget_cost,reserved_cost,state FROM ai_calls').fetchone()
        self.assertEqual((row['cost'],row['budget_cost'],row['reserved_cost'],row['state']),(0.02,None,None,'completed'))
    def test_preflight_failure_releases_reservation_before_provider_request(self):
        adapter=ResponsesAdapter(self.app,transport=lambda *_: (_ for _ in ()).throw(AIUnavailable('pending_ai_credentials')))
        with self.assertRaisesRegex(AIUnavailable,'pending_ai_credentials'):adapter.call('editor','main',{},self.now,'JSON')
        row=self.app.db.execute('SELECT budget_cost,reserved_cost,state FROM ai_calls').fetchone()
        self.assertEqual((row['budget_cost'],row['reserved_cost'],row['state']),(None,None,'failed'))
    def test_unknown_actual_cost_settles_reserved_ceiling_without_losing_budget_accounting(self):
        def reply(*_):return {'status':'completed','usage':{'input_tokens':10,'output_tokens':5},
            'output':[{'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}
        adapter=ResponsesAdapter(self.app,transport=reply);adapter.config['maximum_attempts']=1
        adapter.call('editor','main',{},self.now,'JSON')
        row=self.app.db.execute('SELECT cost,budget_cost,reserved_cost,state FROM ai_calls').fetchone()
        self.assertEqual(row['cost'],None);self.assertEqual(row['reserved_cost'],None)
        self.assertEqual(row['budget_cost'],1.5);self.assertEqual(row['state'],'completed')
        self.assertEqual(usage(self.app,self.now)['day']['budget_cost'],1.5)
    def test_legacy_completed_calls_migrate_without_erasing_unknown_actual_cost(self):
        from model_adapter import schema
        self.app.db.executescript('''CREATE TABLE ai_calls(id TEXT PRIMARY KEY,at TEXT NOT NULL,environment TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,task TEXT NOT NULL,input_hash TEXT NOT NULL,state TEXT NOT NULL,input_tokens INTEGER,output_tokens INTEGER,cost REAL,reserved_tokens INTEGER NOT NULL,reserved_cost REAL,error_code TEXT);
            CREATE TABLE ai_call_details(call_id TEXT PRIMARY KEY,base_url TEXT NOT NULL,reasoning_effort TEXT,reasoning_tokens INTEGER,latency_ms INTEGER,attempt INTEGER NOT NULL,fallback INTEGER NOT NULL,cost_source TEXT,response_id TEXT);''')
        self.app.db.execute('INSERT INTO ai_calls VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',('done',self.now.isoformat(),'production','p','m','t','h','completed',10,5,None,20,1.5,None))
        self.app.db.commit();schema(self.app)
        row=self.app.db.execute('SELECT cost,budget_cost,reserved_cost FROM ai_calls WHERE id="done"').fetchone()
        self.assertEqual((row['cost'],row['budget_cost'],row['reserved_cost']),(None,1.5,None))
    def test_resume_transient_preserves_success(self):
        from nine_image_ai import resume_call
        import urllib.error
        calls=[]
        def reply(*args):
            calls.append(1)
            if len(calls)==1:raise urllib.error.HTTPError('https://example.invalid',429,'limited',{},None)
            return {'status':'completed','usage':{'input_tokens':1,'output_tokens':1},'output':[{'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}
        adapter=ResponsesAdapter(self.app,transport=reply,sleeper=lambda _:None)
        adapter.config['maximum_attempts']=1
        with self.assertRaisesRegex(AIUnavailable,'http_429'):resume_call(adapter,'editor','main',{},self.now,'JSON')
        result=resume_call(adapter,'editor','main',{},self.now,'JSON')
        self.assertEqual(result,resume_call(adapter,'editor','main',{},self.now,'JSON'))
        self.assertEqual(len(calls),2)
    def test_internal_gate_error_keeps_specific_code(self):
        def blocked(*args):raise AIUnavailable('cloud_ai_disabled')
        adapter=ResponsesAdapter(self.app,transport=blocked)
        with self.assertRaisesRegex(AIUnavailable,'cloud_ai_disabled'):
            adapter.call('editor','main',{},self.now,'JSON')
        row=self.app.db.execute('SELECT error_code FROM ai_calls ORDER BY at DESC LIMIT 1').fetchone()
        self.assertEqual(row['error_code'],'cloud_ai_disabled')
    def test_review_edits_preserve_original_assets_and_evidence(self):
        from live_ai_dry_run import apply_verified_review_edits
        import copy
        draft={'title':'浅色砖面 X 暖光入室','body':'浅色石材与浅色石质台面',
               'asset_ids':['a','b','c'],'cover_asset':'a','fact_ids':['fact'],
               'source_url':'https://example.invalid','attribution':'source',
               'hashtags':['a'],'rule_version':'v1'}
        value={'selected_project':'villa-dr','platforms':{p:copy.deepcopy(draft) for p in ('douyin','xiaohongshu')},
               'visual_analysis':{'text':'工作区域'}}
        before=copy.deepcopy(value);revised=apply_verified_review_edits(value)
        self.assertEqual(value,before)
        self.assertEqual(revised['platforms']['douyin']['title'],'浅色砌筑肌理 X 暖光入室')
        self.assertEqual(revised['platforms']['douyin']['body'],'浅色表面与浅色台面')
        self.assertEqual(revised['visual_analysis']['text'],'窗边桌面区域')
        for pl in ('douyin','xiaohongshu'):
            self.assertEqual({k:v for k,v in revised['platforms'][pl].items() if k not in ('title','body')},
                             {k:v for k,v in value['platforms'][pl].items() if k not in ('title','body')})
    def test_formal_default_frequency_limits(self):
        ResponsesAdapter(self.app)
        p={'now':datetime(2026,9,16,10,tzinfo=timezone.utc),'estimated_cost':.5}
        for i in range(30):
            # Twenty older calls in this Shanghai day; ten within the last hour.
            at='2026-09-16T08:00:00+00:00' if i<20 else '2026-09-16T09:30:00+00:00'
            if i==29:check_budget(self.app,p,self.config)
            self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,input_tokens,output_tokens,cost,reserved_tokens,reserved_cost) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (str(i),at,'production','openai_compatible','main','editor','x','completed',1,1,0,2,0))
        self.app.db.commit()
        with self.assertRaisesRegex(GuardBlocked,'rate_limit_hour'):check_budget(self.app,p,self.config)
        p['now']=datetime(2026,9,16,11,tzinfo=timezone.utc)
        with self.assertRaisesRegex(GuardBlocked,'rate_limit_day'):check_budget(self.app,p,self.config)
    def test_cache_only_reuses_and_refuses_changed_input(self):
        calls=[]
        def reply(*args):
            calls.append(1)
            return {'status':'completed','usage':{'input_tokens':1,'output_tokens':1},'output':[{'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}
        adapter=ResponsesAdapter(self.app,transport=reply)
        prior=adapter.call('editor','main',{},self.now,'JSON')
        self.assertEqual(prior,adapter.call('editor','main',{},self.now,'JSON',cache_only=True))
        with self.assertRaisesRegex(AIUnavailable,'required_cached_result_missing_or_changed'):
            adapter.call('editor','main',{'changed':True},self.now,'JSON',cache_only=True)
        self.assertEqual(len(calls),1)
    def test_preparation_scope_preserves_hard_rules(self):
        from live_ai_dry_run import preparation_instruction
        self.assertEqual(preparation_instruction('screen','original'),'original')
        for task in ('editor','review'):
            p=preparation_instruction(task,'original')
            self.assertTrue(p.startswith('original'))
            for phrase in ('never claim authorization','explicit source prohibitions','paid-use restrictions','takedown','Keep attribution and source_url unchanged','platforms must be an empty object'):
                self.assertIn(phrase,p)
    def test_default_five_and_explicit_ten(self):
        def fail():raise SupplierUpstreamError()
        with self.assertRaises(AIUnavailable):self.invoke(fail)
        p={'now':datetime.now(timezone.utc),'estimated_cost':1.5}
        with self.assertRaisesRegex(GuardBlocked,'budget_blocked'):check_budget(self.app,p,self.config)
        config=dict(self.config,dry_run_total_cost=10,daily_cost=10,weekly_cost=10)
        check_budget(self.app,p,config)
        with self.assertRaisesRegex(GuardBlocked,'invalid_dry_run_total_budget'):
            check_budget(self.app,p,dict(config,dry_run_total_cost=21))
        p['estimated_cost']=6
        with self.assertRaisesRegex(GuardBlocked,'budget_blocked'):check_budget(self.app,p,config)
    def test_cumulative_change_preserves_other_guardrails(self):
        from live_ai_dry_run import authorized_budget_config
        original={'dry_run_total_cost':10,'daily_cost':10,'weekly_cost':10,'maximum_attempts':1,'supplier_enforced_total_usd':5}
        revised=authorized_budget_config(original,20)
        self.assertEqual(revised['dry_run_total_cost'],20)
        self.assertEqual(original['dry_run_total_cost'],10)
        self.assertEqual({k:v for k,v in revised.items() if k!='dry_run_total_cost'},
                         {k:v for k,v in original.items() if k!='dry_run_total_cost'})
    def test_twenty_cap_preserves_prior_reservations(self):
        ResponsesAdapter(self.app)
        self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost) VALUES(?,?,?,?,?,?,?,?,?,?)',
            ('prior',self.now.isoformat(),'production','openai_compatible','main','editor','x','unknown',1,10))
        self.app.db.commit()
        config=dict(self.config,dry_run_total_cost=20,daily_cost=20,weekly_cost=20)
        p={'now':self.now,'estimated_cost':10}
        check_budget(self.app,p,config)
        p['estimated_cost']=10.01
        with self.assertRaisesRegex(GuardBlocked,'budget_blocked'):check_budget(self.app,p,config)
    def test_appearance_only_edits_reuse_evidence(self):
        import json,copy
        from pathlib import Path
        from live_ai_dry_run import apply_verified_review_edits
        draft={'title':'浅色砖面 X 暖光入室','body':'浅色砖面先收住建筑轮廓。两侧柔和的透光表面提亮背景',
               'asset_ids':['a'],'cover_asset':'a','fact_ids':['f'],'source_url':'source',
               'attribution':'credit','hashtags':['建筑'],'rule_version':'v1'}
        value={'platforms':{p:copy.deepcopy(draft) for p in ('douyin','xiaohongshu')},
               'visual_analysis':'横向与竖向砌筑纹理，两侧透光表面'}
        before=copy.deepcopy(value)
        revised=apply_verified_review_edits(value,appearance_only=True)
        self.assertEqual(value,before)
        self.assertEqual(revised['platforms']['douyin']['title'],'浅色横竖纹理 X 暖光入室')
        self.assertIn('浅色墙面上的横竖纹理',revised['platforms']['douyin']['body'])
        self.assertNotIn('砌筑',json.dumps(revised,ensure_ascii=False))
        self.assertNotIn('透光',json.dumps(revised,ensure_ascii=False))
        self.assertEqual(revised,apply_verified_review_edits(revised,appearance_only=True))
    def test_continuation_only_two_attempts(self):
        calls=[]
        def fail(*args):calls.append(1);raise SupplierUpstreamError()
        adapter=ResponsesAdapter(self.app,transport=fail,sleeper=lambda _:None)
        adapter.upstream_attempt_limit=2
        with self.assertRaisesRegex(AIUnavailable,'upstream_error'):adapter.call('editor','main',{},self.now,'JSON')
        self.assertEqual(len(calls),2)


for name in list(UpstreamTests.__dict__):
    if name.startswith('test_') and name not in BudgetResumeTests.__dict__:setattr(BudgetResumeTests,name,None)
del UpstreamTests

if __name__=='__main__':unittest.main()
