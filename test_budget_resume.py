import unittest
from unittest.mock import patch
from datetime import datetime,timezone
from test_upstream_errors import UpstreamTests
from ai_guardrails import check_budget,GuardBlocked
from model_adapter import ResponsesAdapter,AIUnavailable,usage
from upstream_errors import SupplierUpstreamError


class BudgetResumeTests(UpstreamTests):
    def token_config(self,**updates):
        cfg=dict(ResponsesAdapter(self.app).config,per_run_tokens=100000,per_slot_tokens=100000,
                 weekly_tokens=200000,per_run_call_limit=30,per_slot_call_limit=15,
                 weekly_call_limit=210,emergency_usd_cap=130)
        cfg.update(updates);return cfg
    def test_normal_token_budget_ignores_historical_lifetime_usd_reservations(self):
        ResponsesAdapter(self.app);self.app.ai_run_id='run-new'
        self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost) VALUES(?,?,?,?,?,?,?,?,?,?)',
            ('old',self.now.isoformat(),'production','openai_compatible','main','editor','old','failed',100,40))
        self.app.db.commit()
        p={'now':self.now,'estimated_cost':1.5,'estimated_total_tokens':1000,'run_id':'run-new','slot_key':None}
        check_budget(self.app,p,self.token_config(weekly_tokens=1000000))
    def test_token_run_guard_and_emergency_usd_guard_are_independent(self):
        ResponsesAdapter(self.app);self.app.ai_run_id='run-new'
        p={'now':self.now,'estimated_cost':1.5,'estimated_total_tokens':101,'run_id':'run-new','slot_key':None}
        with self.assertRaisesRegex(GuardBlocked,'token_budget_run'):
            check_budget(self.app,p,self.token_config(per_run_tokens=100))
        with self.assertRaisesRegex(GuardBlocked,'emergency_usd_cap'):
            check_budget(self.app,dict(p,estimated_total_tokens=1),self.token_config(emergency_usd_cap=1))
    def test_manual_run_skips_periodic_limits_but_keeps_run_slot_and_usd_caps(self):
        from model_adapter import schema
        schema(self.app);self.app.ai_run_id='manual-run'
        self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost,run_id,slot_key,total_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('prior',self.now.isoformat(),'production','p','m','editor','prior','completed',100,1.5,'prior-run','old-slot',100))
        self.app.db.commit()
        config=self.token_config(daily_tokens=1,weekly_tokens=1,per_run_tokens=100,per_slot_tokens=100,
                                 per_run_call_limit=84,per_slot_call_limit=15,weekly_call_limit=1,
                                 per_hour_call_limit=1,per_day_call_limit=1)
        call={'now':self.now,'estimated_cost':1.5,'estimated_total_tokens':50,'run_id':'manual-run','slot_key':'new-slot',
              'manual_override':True,'trigger_source':'manual'}
        with patch.dict('os.environ',{'MAX_AI_CALLS_PER_HOUR':'1','MAX_AI_CALLS_PER_DAY':'1'}):
            check_budget(self.app,call,config)
            with self.assertRaisesRegex(GuardBlocked,'rate_limit_hour'):
                check_budget(self.app,dict(call,manual_override=False,trigger_source='scheduler'),config)
        with self.assertRaisesRegex(GuardBlocked,'token_budget_run'):
            check_budget(self.app,dict(call,estimated_total_tokens=101),config)
        with self.assertRaisesRegex(GuardBlocked,'token_budget_slot'):
            check_budget(self.app,call,{**config,'per_slot_tokens':49})
        with self.assertRaisesRegex(GuardBlocked,'emergency_usd_cap'):
            check_budget(self.app,dict(call,estimated_cost=131),config)
    def test_manual_call_and_slot_caps_remain_hard_limits(self):
        from model_adapter import schema
        schema(self.app);slot='manual|day|primary'
        config=self.token_config(per_run_call_limit=84,per_slot_call_limit=15,per_run_tokens=100000,
                                 per_slot_tokens=100000,weekly_tokens=1,daily_tokens=1,weekly_call_limit=1)
        call={'now':self.now,'estimated_cost':1,'estimated_total_tokens':1,'run_id':'manual-run','slot_key':slot,
              'manual_override':True,'trigger_source':'manual'}
        rows=[(f'run-{i}',self.now.isoformat(),'production','p','m','editor',str(i),'completed',1,None,None,'manual-run',slot,1,None) for i in range(84)]
        self.app.db.executemany('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost,error_code,run_id,slot_key,total_tokens,cached_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',rows)
        self.app.db.commit()
        with self.assertRaisesRegex(GuardBlocked,'call_limit_run'):check_budget(self.app,call,config)
        self.app.db.execute('DELETE FROM ai_calls WHERE run_id="manual-run"')
        rows=[(f'slot-{i}',self.now.isoformat(),'production','p','m','editor',str(i),'failed' if i%2 else 'completed',1,None,None,'old-run',slot,1,None) for i in range(15)]
        self.app.db.executemany('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost,error_code,run_id,slot_key,total_tokens,cached_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',rows)
        self.app.db.commit()
        check_budget(self.app,call,config)
        current=[(f'current-{i}',self.now.isoformat(),'production','p','m','editor',f'current-{i}','completed',1,None,None,'manual-run',slot,1,None) for i in range(15)]
        self.app.db.executemany('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost,error_code,run_id,slot_key,total_tokens,cached_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',current)
        self.app.db.commit()
        with self.assertRaisesRegex(GuardBlocked,'call_limit_slot'):check_budget(self.app,call,config)
    def test_budget_guard_logs_reason_token_limits_and_run_call_delta(self):
        import json
        from datetime import timedelta
        from ai_guardrails import schema
        schema(self.app)
        ResponsesAdapter(self.app)
        self.app.ai_run_id='run-test';self.app.weekly_ai_calls_at_start=0
        self.app.weekly_slot_context={'plan_id':'week-test','role':'primary','project_id':'project-test'}
        self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost) VALUES(?,?,?,?,?,?,?,?,?,?)',
            ('old',(self.now-timedelta(days=14)).isoformat(),'production','openai_compatible','main','editor','old','failed',1,100))
        self.app.db.commit()
        cfg=self.token_config(per_run_tokens=1,daily_tokens=1,weekly_tokens=100000,per_slot_tokens=100000,per_call_token_caps={'editor':100000})
        (self.app.root/'ai_config.json').write_text(json.dumps(cfg))
        with patch.dict('os.environ',{'GITHUB_RUN_ID':'run-test'}):
            with self.assertRaisesRegex(GuardBlocked,'token_budget_run'):
                ResponsesAdapter(self.app,transport=lambda *_:self.fail('provider must not be called')).call('editor','main',{},self.now,'JSON')
        row=self.app.db.execute('SELECT reason,context FROM ai_guard_events').fetchone()
        context=json.loads(row['context'])
        self.assertEqual(row['reason'],'token_budget_run')
        self.assertEqual((context['run_tokens'],context['run_token_limit']), (0,1))
        self.assertEqual((context['run_call_limit'],context['hour_call_limit'],context['day_call_limit']),(30,10,30))
        self.assertEqual((context['unknown_cost_calls'],context['unaccounted_cost_calls']), (0,0))
        self.assertEqual((context['ai_calls_total'],context['ai_calls_delta']), (0,0))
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
    def test_provider_usage_fields_are_persisted_only_when_reported(self):
        def reply(*_):return {'status':'completed','usage':{'input_tokens':10,'output_tokens':5,'total_tokens':15,
            'input_tokens_details':{'cached_tokens':2},'output_tokens_details':{'reasoning_tokens':1}},
            'output':[{'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}
        adapter=ResponsesAdapter(self.app,transport=reply);adapter.config['maximum_attempts']=1
        adapter.call('editor','main',{},self.now,'JSON')
        row=self.app.db.execute('SELECT input_tokens,output_tokens,total_tokens,cached_tokens FROM ai_calls').fetchone()
        detail=self.app.db.execute('SELECT reasoning_tokens FROM ai_call_details').fetchone()
        self.assertEqual(tuple(row),(10,5,15,2));self.assertEqual(detail['reasoning_tokens'],1)
        missing=ResponsesAdapter(self.app,transport=lambda *_:{'status':'completed','output':[],'usage':{}})
        missing.config['maximum_attempts']=1
        # Invalid output still records its returned usage as absent, without invented totals.
        with self.assertRaises(AIUnavailable):missing.call('editor','main',{'new':1},self.now,'JSON')
        row=self.app.db.execute('SELECT input_tokens,output_tokens,total_tokens,cached_tokens FROM ai_calls ORDER BY at DESC LIMIT 1').fetchone()
        self.assertEqual(tuple(row),(None,None,None,None))
    def test_weekly_and_slot_token_and_call_caps(self):
        ResponsesAdapter(self.app);self.app.ai_run_id='fresh-run';slot='week-test|2026-09-28|primary'
        self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost,run_id,slot_key,total_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('old-week',self.now.isoformat(),'production','openai_compatible','main','editor','x','completed',200000,40,'fresh-run',slot,200000))
        self.app.db.commit()
        p={'now':self.now,'estimated_cost':1.5,'estimated_total_tokens':1,'run_id':'fresh-run','slot_key':slot}
        with self.assertRaisesRegex(GuardBlocked,'token_budget_week'):
            check_budget(self.app,p,self.token_config(weekly_tokens=200000,per_run_tokens=300000))
        with self.assertRaisesRegex(GuardBlocked,'call_limit_slot'):
            check_budget(self.app,p,self.token_config(weekly_tokens=1000000,per_slot_tokens=1000000,per_slot_call_limit=1,per_run_tokens=300000))
        with self.assertRaisesRegex(GuardBlocked,'call_limit_week'):
            check_budget(self.app,p,self.token_config(weekly_tokens=1000000,per_slot_tokens=1000000,weekly_call_limit=1,per_run_tokens=300000))
    def test_normal_fourteen_slot_run_fits_call_and_token_guards(self):
        from ai_guardrails import derive_token_budgets
        from model_adapter import schema
        schema(self.app);self.app.ai_run_id='weekly-14';self.app.environment='production'
        cfg=derive_token_budgets([{'task':'visual_analysis','reserved_tokens':68893},
                                  {'task':'editor','reserved_tokens':53121},
                                  {'task':'review','reserved_tokens':61529}])
        self.assertEqual((cfg['per_run_call_limit'],cfg['per_hour_call_limit'],cfg['per_day_call_limit']),(84,84,84))
        self.assertEqual(cfg['per_run_tokens'],cfg['weekly_tokens'])
        self.assertEqual(cfg['per_run_tokens'],14*cfg['per_slot_tokens'])
        for i in range(67):
            self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost,run_id,total_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (f'call-{i}',self.now.isoformat(),'production','p','m','editor',str(i),'completed',60000,0,'weekly-14',20000))
        self.app.db.commit()
        p={'now':self.now,'estimated_cost':0.01,'estimated_total_tokens':60000,'run_id':'weekly-14','slot_key':None}
        check_budget(self.app,p,cfg)
        for i in range(67,84):
            self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost,run_id,total_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (f'call-{i}',self.now.isoformat(),'production','p','m','editor',str(i),'completed',60000,0,'weekly-14',20000))
        self.app.db.commit()
        with patch.dict('os.environ',{'MAX_AI_CALLS_PER_HOUR':'100','MAX_AI_CALLS_PER_DAY':'100'}):
            with self.assertRaisesRegex(GuardBlocked,'call_limit_run'):
                check_budget(self.app,p,cfg)
    def test_guard_caps_cover_normal_fourteen_slot_run(self):
        from ai_guardrails import derive_token_budgets
        cfg=derive_token_budgets([{'task':'visual_analysis','reserved_tokens':68800},
                                  {'task':'editor','reserved_tokens':53121},
                                  {'task':'review','reserved_tokens':62420}])
        slot_tokens=3*(2*cfg['per_call_token_caps']['visual_analysis']+
                       cfg['per_call_token_caps']['editor']+2*cfg['per_call_token_caps']['review'])
        self.assertLessEqual(slot_tokens,cfg['per_slot_tokens'])
        self.assertLessEqual(14*cfg['per_slot_tokens'],cfg['per_run_tokens'])
        self.assertEqual((cfg['per_run_call_limit'],cfg['per_slot_call_limit'],cfg['weekly_call_limit']),(84,15,210))
        self.assertGreaterEqual(cfg['emergency_usd_cap'],cfg['per_run_call_limit']*1.5)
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
        from nine_image_ai import REVIEW_INSTRUCTION
        self.assertEqual(preparation_instruction('screen','original'),'original')
        editor=preparation_instruction('editor','original')
        self.assertTrue(editor.startswith('original'))
        for phrase in ('never claim authorization','explicit source prohibitions','paid-use restrictions','takedown','Keep attribution and source_url unchanged','platforms must be an empty object'):
            self.assertIn(phrase,editor)
        self.assertEqual(preparation_instruction('review','original'),REVIEW_INSTRUCTION)
        self.assertNotIn('verify every factual claim',REVIEW_INSTRUCTION)
    def test_emergency_usd_guard_replaces_cumulative_reservation_admission(self):
        def fail():raise SupplierUpstreamError()
        with self.assertRaises(AIUnavailable):self.invoke(fail)
        p={'now':datetime.now(timezone.utc),'estimated_cost':1.5,'estimated_total_tokens':1,'run_id':self.app.ai_run_id,'slot_key':None}
        check_budget(self.app,p,self.token_config())
        with self.assertRaisesRegex(GuardBlocked,'emergency_usd_cap'):
            check_budget(self.app,dict(p,estimated_cost=131),self.token_config())
    def test_legacy_reservation_is_not_a_lifetime_token_guard(self):
        ResponsesAdapter(self.app);self.app.ai_run_id='fresh-run'
        self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost) VALUES(?,?,?,?,?,?,?,?,?,?)',
            ('old',self.now.isoformat(),'production','openai_compatible','main','editor','x','failed',500000,40))
        self.app.db.commit()
        p={'now':self.now,'estimated_cost':1.5,'estimated_total_tokens':1,'run_id':'fresh-run','slot_key':None}
        check_budget(self.app,p,self.token_config(weekly_tokens=1000000))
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
