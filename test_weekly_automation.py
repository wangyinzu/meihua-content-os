import tempfile,unittest
import os
from unittest.mock import patch
from datetime import datetime,timezone
from pathlib import Path
from fixtures import init_mock
from weekly_automation import schema,create_plan,create_manual_batch,create_supply_checkpoint,run,swap,next_monday,active,supply,authorize_budget,failure_message
from persistence import export_state,restore_state
from control_center import projection

class WeeklyAutomationTests(unittest.TestCase):
    def setUp(self):
        self.github_actions=patch.dict(os.environ,{'GITHUB_ACTIONS':'false'})
        self.github_actions.start();self.addCleanup(self.github_actions.stop)
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.app=init_mock(self.root/'live_ai',base=Path(__file__).parent,count=14);schema(self.app)
        self.now=datetime(2026,9,20,1,0,tzinfo=timezone.utc)
        self.ids=[f'mock-{i:02}' for i in range(1,15)]
    def tearDown(self):self.app.close();self.tmp.cleanup()
    def producer(self,app,pid,now,auto_approve,automated):
        self.assertFalse(auto_approve);self.assertTrue(automated);return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'needs_approval'}
    def test_fourteen_slots_are_seven_primary_backup_days(self):
        plan=create_plan(self.app,self.ids,self.now)
        rows=self.app.db.execute('SELECT day,role,ordinal FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(plan,)).fetchall()
        self.assertEqual(len(rows),14);self.assertEqual(len({r['day'] for r in rows}),7)
        self.assertTrue(all({x['role'] for x in rows if x['day']==d}=={'primary','backup'} for d in {r['day'] for r in rows}))
        self.assertEqual([r['role'] for r in rows],['primary']*7+['backup']*7)
    def test_existing_weekly_slot_schema_migrates_reuse_marker(self):
        app=init_mock(self.root/'legacy_ai',base=Path(__file__).parent,count=0)
        app.db.execute('CREATE TABLE weekly_slots(plan_id TEXT,day TEXT,role TEXT,content_id TEXT,project_id TEXT,status TEXT,ordinal INTEGER)')
        app.db.execute('CREATE TABLE weekly_slot_failures(plan_id TEXT,day TEXT,role TEXT,project_id TEXT,stage TEXT,exception_type TEXT,message TEXT,last_successful_stage TEXT,updated_at TEXT,PRIMARY KEY(plan_id,day,role))')
        schema(app)
        columns={r['name'] for r in app.db.execute('PRAGMA table_info(weekly_slots)')}
        self.assertIn('reused',columns)
        self.assertEqual(app.db.execute('SELECT dflt_value FROM pragma_table_info("weekly_slots") WHERE name="reused"').fetchone()[0],'0')
        failure_columns={r['name'] for r in app.db.execute('PRAGMA table_info(weekly_slot_failures)')}
        self.assertTrue({'candidate_attempts','replacement_count','excluded_project_ids','attempt_run_id'}.issubset(failure_columns))
        self.assertEqual(app.db.execute('SELECT dflt_value FROM pragma_table_info("weekly_slot_failures") WHERE name="excluded_project_ids"').fetchone()[0],"'[]'")
        app.close()
    def test_manual_batches_are_independent_and_auto_weekly_ignores_them(self):
        automatic=create_plan(self.app,self.ids,self.now);self.app.close()
        with patch('weekly_automation.durable_candidates',return_value=self.ids):
            request='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
            one=create_manual_batch(self.root,request,'2026-09-28')
            retry=create_manual_batch(self.root,request,'2026-09-28')
            two=create_manual_batch(self.root,'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb','2026-09-28')
        self.assertNotEqual(one['plan_id'],two['plan_id'])
        self.assertEqual(retry['plan_id'],one['plan_id']);self.assertEqual(retry['state'],'already_created')
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai');schema(self.app)
        self.assertEqual(active(self.app)['id'],automatic)
        for result in (one,two):
            slots=self.app.db.execute('SELECT status,role FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(result['plan_id'],)).fetchall()
            self.assertEqual(len(slots),14);self.assertTrue(all(x['status']=='pending' for x in slots))
            self.assertEqual([x['role'] for x in slots],['primary']*7+['backup']*7)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],3)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots WHERE plan_id=?',(automatic,)).fetchone()[0],14)
    def test_manual_batch_produces_only_its_slots_and_requires_existing_candidates(self):
        automatic=create_plan(self.app,self.ids,self.now);self.app.close()
        with patch('weekly_automation.durable_candidates',return_value=self.ids):
            batch=create_manual_batch(self.root,'cccccccc-cccc-4ccc-8ccc-cccccccccccc','2026-09-28')
        calls=[]
        def producer(app,pid,now,auto_approve,automated):
            calls.append(pid);self.assertFalse(automated)
            return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'needs_approval'}
        result=run(self.root,self.now,producer,persist=False,manual_run=True,plan_id=batch['plan_id'])
        self.assertEqual((result['plan_id'],result['completed'],result['failed']),(batch['plan_id'],14,0))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai');schema(self.app)
        self.assertEqual(len(calls),14)
        self.assertEqual(self.app.db.execute('SELECT state FROM weekly_plans WHERE id=?',(automatic,)).fetchone()['state'],'producing')
        with patch('weekly_automation.durable_candidates',return_value=self.ids[:13]), \
             patch('weekly_automation.replenish_unique_candidates',return_value=self.ids[:13]):
            insufficient=create_manual_batch(self.root,'dddddddd-dddd-4ddd-8ddd-dddddddddddd','2026-09-28')
        self.assertEqual(insufficient['state'],'insufficient_unique_inventory')
        self.assertEqual(self.app.db.execute('SELECT state FROM weekly_plans WHERE id=?',(insufficient['plan_id'],)).fetchone()['state'],'insufficient_unique_inventory')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots WHERE plan_id=?',(insufficient['plan_id'],)).fetchone()[0],0)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],3)

    def test_manual_batch_can_run_one_pending_slot_before_the_rest(self):
        self.app.close()
        with patch('weekly_automation.durable_candidates',return_value=self.ids):
            batch=create_manual_batch(self.root,'cccccccc-cccc-4ccc-8ccc-cccccccccccc','2026-09-28')
        calls=[]
        def producer(app,pid,now,auto_approve,automated):
            calls.append(pid);self.assertFalse(automated)
            return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'production_complete'}
        result=run(self.root,self.now,producer,persist=False,manual_run=True,plan_id=batch['plan_id'],slot_numbers=[1])
        self.assertEqual((result['plan_id'],result['completed'],result['failed'],len(result['results'])),(batch['plan_id'],1,0,1))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai');schema(self.app)
        rows=self.app.db.execute('SELECT status FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(batch['plan_id'],)).fetchall()
        self.assertEqual([r['status'] for r in rows],['production_complete']+['pending']*13)
        self.assertEqual(calls,[self.ids[0]])

    def test_insufficient_manual_request_retries_same_empty_batch_after_inventory_recovers(self):
        request='dddddddd-dddd-4ddd-8ddd-dddddddddddd'
        with patch('weekly_automation.durable_candidates',side_effect=[[],self.ids]), \
             patch('weekly_automation.replenish_unique_candidates',return_value=[]):
            blocked=create_manual_batch(self.root,request,'2026-09-28')
            resumed=create_manual_batch(self.root,request,'2026-09-28')
        self.assertEqual(blocked['state'],'insufficient_unique_inventory')
        self.assertEqual((resumed['state'],resumed['plan_id'],resumed['slots']),('producing',blocked['plan_id'],14))
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],1)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM manual_weekly_batches WHERE request_id=?',(request,)).fetchone()[0],1)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots WHERE plan_id=?',(blocked['plan_id'],)).fetchone()[0],14)

    def test_manual_batch_combines_existing_and_replenished_unique_candidates(self):
        existing=self.ids[:5];discovered=[f'new-{i}' for i in range(9)]
        with patch('weekly_automation.durable_candidates',side_effect=[existing,self.ids]), \
             patch('weekly_automation.replenish_unique_candidates',return_value=discovered), \
             patch('weekly_automation.transfer') as transfer:
            batch=create_manual_batch(self.root,'dddddddd-dddd-4ddd-8ddd-dddddddddddd','2026-09-28')
        self.assertEqual((batch['state'],batch['slots'],batch['unique_candidates']),('producing',14,14))
        self.assertEqual(transfer.call_count,9)
        rows=self.app.db.execute('SELECT role,project_id FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(batch['plan_id'],)).fetchall()
        self.assertEqual(len(rows),14);self.assertEqual([r['role'] for r in rows],['primary']*7+['backup']*7)
        self.assertEqual(len({r['project_id'] for r in rows}),14)

    def test_manual_and_auto_never_reuse_historically_completed_projects(self):
        import json
        now=datetime.now(timezone.utc)
        with self.app.db:
            for asset in self.app.rows('assets'):
                asset['data']['durable_store']='private_github_release_v1'
                self.app.db.execute('UPDATE assets SET data=? WHERE id=?',(json.dumps(asset['data']),asset['id']))
        plan=create_plan(self.app,self.ids,now)
        with self.app.db:
            self.app.db.execute("UPDATE weekly_plans SET state='production_complete',updated_at=? WHERE id=?",(now.isoformat(),plan))
            self.app.db.execute("UPDATE weekly_slots SET status='production_complete',content_id='completed-'||ordinal WHERE plan_id=?",(plan,))
        self.app.close()
        with patch('weekly_automation.replenish_unique_candidates',return_value=[]):
            blocked=create_manual_batch(self.root,'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee','2026-10-05')
        self.assertEqual((blocked['state'],blocked['unique_candidates'],blocked['missing'],blocked['slots']),('insufficient_unique_inventory',0,14,0))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai');schema(self.app)
        self.assertIn('missing 14',self.app.db.execute('SELECT error FROM weekly_plans WHERE id=?',(blocked['plan_id'],)).fetchone()['error'])
        with self.assertRaisesRegex(ValueError,'insufficient_unique_inventory:0/14'):
            create_plan(self.app,self.ids,self.now)
    def test_recovery_selects_the_requested_manual_batch_excluded_from_auto_weekly(self):
        automatic=create_plan(self.app,self.ids,self.now);self.app.close()
        with patch('weekly_automation.durable_candidates',return_value=self.ids):
            batch=create_manual_batch(self.root,'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee','2026-09-28')
        from live_ai_dry_run import PreparationRuntime
        app=PreparationRuntime(self.root/'live_ai');schema(app)
        app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(batch['plan_id'],))
        app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=?',(batch['plan_id'],));app.db.commit();app.close()
        seen=[]
        def producer(app,pid,now,auto_approve,automated):
            seen.append((pid,auto_approve,automated))
            return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'needs_approval'}
        result=run(self.root,self.now,producer,persist=False,recovery=True,plan_id=batch['plan_id'],slot_numbers=[1])
        self.assertEqual(result['plan_id'],batch['plan_id']);self.assertEqual((result['completed'],result['failed']),(1,13))
        self.assertEqual(len(seen),1);self.assertEqual(seen[0],(self.ids[0],False,False))
        self.app=PreparationRuntime(self.root/'live_ai');schema(self.app)
        self.assertEqual(active(self.app)['id'],automatic)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],2)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots WHERE plan_id=?',(batch['plan_id'],)).fetchone()[0],14)
    def test_weekly_budget_migrates_from_history_to_token_first_caps(self):
        from model_adapter import schema as ai_schema
        ai_schema(self.app)
        for task,tokens in (('visual_analysis',70000),('editor',50000),('review',60000)):
            self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,reserved_tokens,reserved_cost) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (task,self.now.isoformat(),'production','openai_compatible','main',task,task,'completed',tokens,1.5))
        self.app.db.commit()
        path=self.root/'live_ai'/'ai_config.json';path.write_text('{"token_budget_version":1,"per_run_tokens":2580000,"dry_run_total_cost":25,"daily_cost":25,"weekly_cost":25,"supplier_enforced_total_usd":5}')
        import json
        limits=authorize_budget(Path(os.path.relpath(self.root,Path.cwd())))
        self.assertEqual(limits['per_call_token_caps'],{'visual_analysis':86000,'editor':62500,'review':75000})
        self.assertEqual((limits['per_slot_tokens'],limits['per_run_tokens'],limits['daily_tokens'],limits['weekly_tokens']),(1153500,16149000,16149000,16149000))
        self.assertEqual((limits['per_run_call_limit'],limits['per_hour_call_limit'],limits['per_day_call_limit'],limits['per_slot_call_limit'],limits['weekly_call_limit']),(84,84,84,15,210))
        self.assertEqual(limits['emergency_usd_cap'],130)
        config=json.loads(path.read_text())
        self.assertEqual(config['emergency_usd_cap'],130)
        self.assertEqual((config['dry_run_total_cost'],config['daily_cost'],config['weekly_cost']),(None,None,None))
        self.assertEqual(config['legacy_usd_budget'],{'daily_cost':25,'weekly_cost':25,'dry_run_total_cost':25})
        self.assertEqual(config['supplier_enforced_total_usd'],5)
        self.assertEqual(config['token_budget_version'],2)
    def test_existing_v2_budget_syncs_emergency_cap_without_changing_token_caps(self):
        import json
        path=self.root/'live_ai'/'ai_config.json'
        original={'token_budget_version':2,'emergency_usd_cap':100,'per_call_token_caps':{'editor':66402},
                  'per_slot_tokens':1183356,'per_run_tokens':16566984,'daily_tokens':16566984,'weekly_tokens':16566984,
                  'per_run_call_limit':84,'per_hour_call_limit':84,'per_day_call_limit':84,'per_slot_call_limit':15,'weekly_call_limit':210}
        path.write_text(json.dumps(original),encoding='utf-8')
        limits=authorize_budget(Path(os.path.relpath(self.root,Path.cwd())))
        updated=json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(updated['emergency_usd_cap'],130)
        self.assertEqual({k:v for k,v in updated.items() if k!='emergency_usd_cap'},
                         {k:v for k,v in original.items() if k!='emergency_usd_cap'})
        self.assertEqual(limits['per_slot_tokens'],original['per_slot_tokens'])
    def test_control_center_projects_token_budget_and_emergency_cap(self):
        import json
        path=self.root/'live_ai'/'ai_config.json'
        path.write_text(json.dumps({'weekly_tokens':1000,'daily_tokens':200,'per_run_tokens':300,
            'per_slot_tokens':100,'per_call_token_caps':{'editor':50},'weekly_call_limit':210,
            'per_run_call_limit':84,'per_hour_call_limit':84,'per_day_call_limit':84,
            'emergency_usd_cap':130,'publishing_disabled':True}))
        value,_=projection(self.root/'live_ai','local')
        self.assertEqual(value['token_budget']['budget_tokens'],1000)
        self.assertEqual(value['token_budget']['remaining_tokens'],1000)
        self.assertIsNone(value['token_budget']['input_tokens'])
        self.assertIsNone(value['token_budget']['cached_tokens'])
        self.assertIsNone(value['token_budget']['reasoning_tokens'])
        self.assertEqual(value['limits']['per_call_token_caps'],{'editor':50})
        self.assertEqual((value['limits']['per_run_call_limit'],value['limits']['per_hour_call_limit'],value['limits']['per_day_call_limit']),(84,84,84))
        self.assertEqual(value['token_budget']['emergency_usd_cap_per_run'],130)
        self.assertTrue(value['controls']['publishing_disabled'])
    def test_successful_weekly_checkpoint_clears_older_provider_error(self):
        create_plan(self.app,self.ids,self.now)
        with self.app.db:self.app.event('nine_image_real_ai_result',{'status':'recoverable','error':'TimeoutError'})
        result=run(self.root,self.now,self.producer,persist=False)
        self.assertEqual((result['state'],result['completed'],result['failed']),('production_complete',14,0))
        value,_=projection(self.root/'live_ai','local')
        self.assertEqual(value['status'],'Healthy')
        self.assertEqual(value['provider_status'],'Healthy')
        self.assertIsNone(value['error'])
        self.assertEqual(value['retry_count'],0)
    def test_supply_checkpoint_survives_for_daily_resume(self):
        plan=create_supply_checkpoint(self.app,self.now)
        checkpoint=active(self.app)
        self.assertEqual((checkpoint['id'],checkpoint['state']),(plan,'supplying'))
        create_plan(self.app,self.ids,self.now)
        self.assertEqual(active(self.app)['state'],'producing')
    def test_insufficient_auto_supply_resumes_friday_without_replacing_plan(self):
        thursday=datetime(2026,10,1,1,0,tzinfo=timezone.utc)
        plan=create_supply_checkpoint(self.app,thursday)
        started=self.app.db.execute('SELECT started_at FROM weekly_plans WHERE id=?',(plan,)).fetchone()[0]
        with self.app.db:self.app.db.execute('UPDATE weekly_plans SET state="insufficient_unique_inventory" WHERE id=?',(plan,))
        self.assertIsNone(active(self.app));self.app.close()
        with patch('weekly_automation.init_mock',side_effect=lambda target,base,count:init_mock(target,Path(__file__).parent,count)), \
             patch('weekly_automation.replenish_unique_candidates',return_value=self.ids) as replenish, \
             patch('weekly_automation.transfer'):
            result=supply(self.root,now=datetime(2026,10,2,1,0,tzinfo=timezone.utc))
        self.assertEqual((result['state'],result['plan_id']),('producing',plan))
        replenish.assert_called_once()
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],1)
        row=self.app.db.execute('SELECT * FROM weekly_plans WHERE id=?',(plan,)).fetchone()
        self.assertEqual((row['week_start'],row['started_at']),('2026-10-05',started))
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots WHERE plan_id=?',(plan,)).fetchone()[0],14)
    def test_auto_supply_does_not_resume_a_blocked_manual_batch(self):
        with patch('weekly_automation.durable_candidates',return_value=[]), \
             patch('weekly_automation.replenish_unique_candidates',return_value=[]):
            batch=create_manual_batch(self.root,'dddddddd-dddd-4ddd-8ddd-dddddddddddd','2026-10-05')
        self.app.close()
        with patch('weekly_automation.init_mock',side_effect=lambda target,base,count:init_mock(target,Path(__file__).parent,count)), \
             patch('weekly_automation.replenish_unique_candidates') as replenish:
            result=supply(self.root,now=datetime(2026,10,2,1,0,tzinfo=timezone.utc))
        self.assertEqual(result,{'state':'not_due'});replenish.assert_not_called()
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute('SELECT state FROM weekly_plans WHERE id=?',(batch['plan_id'],)).fetchone()[0],'insufficient_unique_inventory')
    def test_insufficient_auto_supply_records_remaining_gap_and_safety_stop(self):
        plan=create_supply_checkpoint(self.app,datetime(2026,10,1,1,0,tzinfo=timezone.utc))
        with self.app.db:self.app.db.execute('UPDATE weekly_plans SET state="insufficient_unique_inventory" WHERE id=?',(plan,))
        self.app.close()
        def replenish(public,app,now,diagnostics):
            diagnostics.update(rounds=6,stop_reason='request_safety_limit',requests=1800)
            return self.ids[:11]
        with patch('weekly_automation.init_mock',side_effect=lambda target,base,count:init_mock(target,Path(__file__).parent,count)), \
             patch('weekly_automation.replenish_unique_candidates',side_effect=replenish):
            result=supply(self.root,now=datetime(2026,10,2,1,0,tzinfo=timezone.utc))
        self.assertEqual((result['state'],result['missing']),('insufficient_unique_inventory',3))
        self.assertEqual(result['discovery']['stop_reason'],'request_safety_limit')
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],1)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots').fetchone()[0],0)
        event=__import__('json').loads(self.app.db.execute('SELECT data FROM events WHERE kind="weekly_supply_insufficient" ORDER BY id DESC LIMIT 1').fetchone()[0])
        self.assertEqual((event['plan_id'],event['discovery']['requests']),(plan,1800))
    def test_supply_cli_exits_unsuccessfully_when_unique_inventory_is_insufficient(self):
        import io,runpy
        from contextlib import redirect_stdout
        output=io.StringIO()
        with patch('fixtures.init_mock',side_effect=lambda target,base,count:init_mock(target,Path(__file__).parent,count)), \
             patch('six_project_production.durable_candidates',return_value=[]), \
             patch('public_assets.discover',return_value={'inventory':{'candidate_project_ids':[]}}), \
             patch('sys.argv',['weekly_automation.py','supply','--root',str(self.root),'--force']),redirect_stdout(output):
            with self.assertRaises(SystemExit) as caught:
                runpy.run_path(str(Path(__file__).parent/'weekly_automation.py'),run_name='__main__')
        self.assertIn('missing 14',str(caught.exception.code))
        self.assertIn('insufficient_unique_inventory',output.getvalue())
    def test_weekly_workflow_verifies_restored_durable_checkpoint_before_ai(self):
        import io,textwrap
        from contextlib import redirect_stdout
        plan=create_plan(self.app,self.ids,self.now)
        with self.app.db:self.app.db.execute('UPDATE settings SET value=? WHERE key="environment"',(__import__('json').dumps('production'),))
        self.app.config.update(ai_enabled=False,publishing_disabled=True)
        self.app.config_path.write_text(__import__('json').dumps(self.app.config),encoding='utf-8')
        (self.root/'live_ai/ai_config.json').write_text(__import__('json').dumps({'daily_cost':5,'weekly_cost':25,'dry_run_total_cost':25}),encoding='utf-8')
        authorize_budget(self.root);payload=export_state(self.root)
        runner=self.root/'workflow-check';runner.mkdir();restore_state(payload,runner/'runtime')
        workflow=(Path(__file__).parent/'.github/workflows/weekly-content-cycle.yml').read_text(encoding='utf-8')
        step=workflow.split('      - name: Verify durable budget migration and checkpoint before AI\n',1)[1]
        script=textwrap.dedent(step.split('        run: |\n',1)[1].split('      - name:',1)[0])
        script='\n'.join(script.strip().splitlines()[1:-1])
        previous=Path.cwd()
        try:
            os.chdir(runner)
            with patch.dict(os.environ,{'EXPECTED_PLAN_ID':plan,'EXPECTED_REUSE_PLAN_ID':plan}), \
                 patch('persistence.GitHubBranchStore') as store,redirect_stdout(io.StringIO()) as output:
                store.return_value.load.return_value=payload
                exec(compile(script,'weekly-workflow-durable-verification','exec'),{})
            self.assertIn('verified durable token_budget_version=2',output.getvalue())
        finally:os.chdir(previous)
    def test_supply_persists_newly_qualified_discovery_candidates(self):
        self.app.close()
        from live_ai_dry_run import PreparationRuntime
        report={'inventory':{'candidate_project_ids':['new-candidate']}}
        with patch('weekly_automation.init_mock',side_effect=lambda target,base,count:init_mock(target,Path(__file__).parent,count)), \
             patch('weekly_automation.discover',side_effect=[report,report]), \
             patch('weekly_automation.durable_candidates',side_effect=[[],['new-candidate'],['new-candidate']]), \
             patch('weekly_automation.sync_qualified') as sync, \
             patch('weekly_automation.GitHubReleaseStore') as release_store:
            result=supply(self.root,now=self.now,force=True)
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(result['state'],'insufficient_unique_inventory')
        sync.assert_called_once_with(unittest.mock.ANY,release_store.return_value,{'new-candidate'})
        config=__import__('json').loads((self.root/'public_test'/'config.json').read_text(encoding='utf-8'))['public_collection']
        from architecture_source_registry import active_source_urls
        self.assertEqual(config['sources'],active_source_urls())
        self.assertEqual((config['projects_per_run'],config['max_inventory_projects'],config['daily_download_mb']),
                         (4,120,2048))

    def test_refill_budget_allows_multiple_rounds_beyond_old_request_cap(self):
        from weekly_automation import replenish_unique_candidates
        public=init_mock(self.root/'public_test',base=Path(__file__).parent,count=0)
        ids=[f'new-{i}' for i in range(14)]
        reports=[{'inventory':{'candidate_project_ids':[]}},{'inventory':{'candidate_project_ids':ids}}]
        def collect(*args,**kwargs):
            client=kwargs['client']
            self.assertEqual(client.MAX_REQUESTS,1800)
            self.assertEqual(client.budget,2048*1024**2)
            self.assertEqual(public.config['public_collection']['max_inventory_projects'],120)
            report=reports.pop(0)
            pending={'source':['next']} if not report['inventory']['candidate_project_ids'] else {}
            (public.root/'public_collection_checkpoint.json').write_text(
                __import__('json').dumps({'pending':pending}),encoding='utf-8')
            if pending:client.requests=120
            return report
        try:
            with patch('weekly_automation.discover',side_effect=collect) as discover, \
                 patch('weekly_automation.durable_candidates',side_effect=[[],[],ids]), \
                 patch('weekly_automation.sync_qualified'), \
                 patch('weekly_automation.GitHubReleaseStore'):
                result=replenish_unique_candidates(public,self.app,self.now)
        finally:public.close()
        self.assertEqual(result,ids)
        self.assertEqual(discover.call_count,2)

    def test_discovery_continues_across_batches_until_fourteen_unique_projects(self):
        from weekly_automation import replenish_unique_candidates
        public=init_mock(self.root/'public_test',base=Path(__file__).parent,count=0)
        ids=[f'new-{i}' for i in range(14)]
        reports=[{'inventory':{'candidate_project_ids':[]}},
                 {'inventory':{'candidate_project_ids':ids}}]
        def collect(*args,**kwargs):
            report=reports.pop(0)
            (public.root/'public_collection_checkpoint.json').write_text(
                __import__('json').dumps({'pending':{'source':['next']}} if reports else {'pending':{}}))
            return report
        try:
            with patch('weekly_automation.discover',side_effect=collect) as discover, \
             patch('weekly_automation.durable_candidates',side_effect=[[],[],ids]), \
             patch('weekly_automation.sync_qualified') as sync, \
             patch('weekly_automation.GitHubReleaseStore') as release_store:
                result=replenish_unique_candidates(public,self.app,self.now)
        finally:public.close()
        self.assertEqual(result,ids);self.assertEqual(discover.call_count,2)
        sync.assert_called_once_with(public,release_store.return_value,set(ids))

    def test_discovery_does_not_treat_newly_processed_sources_as_exhausted(self):
        from weekly_automation import replenish_unique_candidates
        public=init_mock(self.root/'public_test',base=Path(__file__).parent,count=0)
        ids=[f'new-{i}' for i in range(14)]
        reports=[{'inventory':{'candidate_project_ids':[]}},{'inventory':{'candidate_project_ids':ids},
                  'results':[{'status':'imported','candidate_state':'rejected_insufficient_images',
                              'image_check':{'rejected':[{'reason':'low_quality'}]}}]}]
        def collect(*args,**kwargs):
            report=reports.pop(0)
            checkpoint={'processed':['https://source.example/project-a'],'pending':{}}
            (public.root/'public_collection_checkpoint.json').write_text(
                __import__('json').dumps(checkpoint),encoding='utf-8')
            return report
        try:
            diagnostics={}
            with patch('weekly_automation.discover',side_effect=collect) as discover, \
             patch('weekly_automation.durable_candidates',side_effect=[[],[],ids]), \
             patch('weekly_automation.sync_qualified'), \
             patch('weekly_automation.GitHubReleaseStore'):
                result=replenish_unique_candidates(public,self.app,self.now,diagnostics)
        finally:public.close()
        self.assertEqual(result,ids);self.assertEqual(discover.call_count,2)
        self.assertEqual(diagnostics['rounds'],2)
        self.assertEqual(diagnostics['result_statuses'],{'rejected_insufficient_images':1})
        self.assertEqual(diagnostics['image_rejections'],{'low_quality':1})

    def test_insufficient_image_candidate_gets_explicit_rejection_reason(self):
        from weekly_automation import replenish_unique_candidates
        public=init_mock(self.root/'public_test',base=Path(__file__).parent,count=0)
        report={'inventory':{'candidate_project_ids':[]},'results':[{
            'source':'https://source.example/project','status':'imported',
            'candidate_state':'rejected_insufficient_images',
            'image_check':{'effective_count':7,'rejected':[{'reason':'low_quality'}]}}]}
        try:
            diagnostics={}
            with patch('weekly_automation.discover',return_value=report), \
                 patch('weekly_automation.durable_candidates',return_value=[]):
                replenish_unique_candidates(public,self.app,self.now,diagnostics)
        finally:public.close()
        self.assertEqual(diagnostics['candidate_rejections'],{'effective_image_count_7_below_9':1})

    def test_discovery_stops_when_no_candidates_pending_or_new_source_urls_remain(self):
        from weekly_automation import replenish_unique_candidates
        public=init_mock(self.root/'public_test',base=Path(__file__).parent,count=0)
        try:
            with patch('weekly_automation.discover',return_value={'inventory':{'candidate_project_ids':[]}}) as discover, \
             patch('weekly_automation.durable_candidates',return_value=[]):
                result=replenish_unique_candidates(public,self.app,self.now)
        finally:public.close()
        self.assertEqual(result,[]);self.assertEqual(discover.call_count,1)

    def test_auto_supply_uses_live_history_and_records_insufficient_unique_inventory(self):
        self.app.close();seen=[]
        def no_unique(candidates,history_app=None,now=None):
            seen.append(history_app is not None and history_app.environment=='mock')
            return []
        with patch('weekly_automation.init_mock',side_effect=lambda target,base,count:init_mock(target,Path(__file__).parent,count)), \
             patch('weekly_automation.durable_candidates',side_effect=no_unique), \
             patch('weekly_automation.discover',return_value={'inventory':{'candidate_project_ids':[]}}):
            result=supply(self.root,now=self.now,force=True)
        self.assertEqual(result['state'],'insufficient_unique_inventory')
        self.assertEqual(seen,[True,True])
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai');schema(self.app)
        row=self.app.db.execute('SELECT state,error FROM weekly_plans').fetchone()
        self.assertEqual(row['state'],'insufficient_unique_inventory')
        self.assertIn('unique projects',row['error']);self.assertIn('missing 14',row['error'])
    def test_inventory_only_supply_never_creates_production_plan_or_slots(self):
        self.app.close()
        from live_ai_dry_run import PreparationRuntime
        ids=[f'candidate-{i}' for i in range(14)]
        with patch('weekly_automation.init_mock',side_effect=lambda target,base,count:init_mock(target,Path(__file__).parent,count)), \
             patch('weekly_automation.durable_candidates',return_value=ids), \
             patch('weekly_automation.transfer') as transfer:
            result=supply(self.root,now=self.now,force=True,inventory_only=True)
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(result,{'state':'supply_complete','qualified':14})
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],0)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots').fetchone()[0],0)
        transfer.assert_not_called()
    def test_end_to_end_mock_checkpoint_and_idempotent_resume(self):
        create_plan(self.app,self.ids,self.now);self.app.close()
        result=run(self.root,self.now,self.producer,persist=False)
        self.assertEqual((result['state'],result['completed'],result['failed']),('production_complete',14,0))
        again=run(self.root,self.now,self.producer,persist=False);self.assertEqual(again['state'],'no_active_plan')
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_manual_batch_automatically_retries_a_recoverable_slot(self):
        plan=create_plan(self.app,self.ids,self.now)
        self.app.db.execute('INSERT INTO manual_weekly_batches VALUES(?,?)',(plan,'manual-recovery-request-1'));self.app.db.commit();self.app.close()
        from model_adapter import AIUnavailable
        attempts={}
        def transient(app,pid,now,auto_approve,automated):
            attempts[pid]=attempts.get(pid,0)+1
            self.assertFalse(automated)
            if pid==self.ids[0] and attempts[pid]==1:raise AIUnavailable('independent_review_not_passed')
            return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'needs_approval'}
        result=run(self.root,self.now,transient,persist=False,manual_run=True,plan_id=plan,slot_numbers=list(range(1,15)))
        self.assertEqual((result['state'],result['completed'],result['failed'],result['auto_repaired_slots']),('production_complete',14,0,1))
        self.assertEqual(attempts[self.ids[0]],2)
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_candidate_review_failures_are_replaced_without_changing_slot_count(self):
        import json
        plan=create_plan(self.app,self.ids,self.now);self.app.close();replacement='replacement-unique-project'
        def fake_public(target,base,count):
            public=init_mock(target,base=Path(__file__).parent,count=0)
            with public.db:public.db.execute('INSERT INTO projects VALUES(?,?)',(replacement,json.dumps({'name':'Replacement Unique Project','source':'https://example.test/projects/replacement'})))
            return public
        def fake_transfer(public,app,pid):
            project=next(p for p in public.rows('projects') if p['id']==pid)
            with app.db:app.db.execute('INSERT INTO projects VALUES(?,?)',(pid,json.dumps(project['data'])))
        calls={}
        def producer(app,pid,now,auto_approve,automated):
            calls[pid]=calls.get(pid,0)+1
            if pid==self.ids[0]:raise __import__('model_adapter').AIUnavailable('independent_review_not_passed')
            return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'needs_approval'}
        with patch('weekly_automation.init_mock',side_effect=fake_public), \
             patch('weekly_automation.replenish_unique_candidates',return_value=self.ids+[replacement]), \
             patch('weekly_automation.transfer',side_effect=fake_transfer):
            result=run(self.root,self.now,producer,persist=False)
        self.assertEqual((result['state'],result['completed'],result['failed'],result['auto_repaired_slots']),('production_complete',14,0,1))
        self.assertEqual(calls[self.ids[0]],2);self.assertEqual(calls[replacement],1)
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        slots=self.app.db.execute('SELECT project_id,status FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(plan,)).fetchall()
        self.assertEqual(len(slots),14);self.assertEqual(slots[0]['project_id'],replacement)
        self.assertEqual(len({r['project_id'] for r in slots}),14)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slot_failures WHERE plan_id=?',(plan,)).fetchone()[0],0)
    def test_budget_guard_stops_without_retry_or_candidate_replacement(self):
        plan=create_plan(self.app,self.ids,self.now);self.app.close();calls=[]
        def blocked(app,pid,now,auto_approve,automated):
            calls.append(pid);raise __import__('model_adapter').AIUnavailable('call_limit_run')
        with patch('weekly_automation.replenish_unique_candidates') as discover:
            with self.assertRaisesRegex(RuntimeError,'weekly_auto_recovery_blocked:call_limit_run'):
                run(self.root,self.now,blocked,persist=False)
        self.assertEqual(calls,[self.ids[0]]);discover.assert_not_called()
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute('SELECT completed FROM weekly_plans WHERE id=?',(plan,)).fetchone()[0],0)
    def test_legacy_provider_failure_can_resume_without_replacing_the_slot(self):
        plan=create_plan(self.app,self.ids,self.now)
        slot=self.app.db.execute('SELECT * FROM weekly_slots WHERE plan_id=? AND ordinal=4',(plan,)).fetchone()
        with self.app.db:
            self.app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(plan,))
            self.app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=? AND ordinal=4',(plan,))
            self.app.db.execute('''INSERT INTO weekly_slot_failures
                (plan_id,day,role,project_id,stage,exception_type,message,last_successful_stage,updated_at,candidate_attempts)
                VALUES(?,?,?,?,?,?,?,?,?,2)''',(plan,slot['day'],slot['role'],slot['project_id'],
                'review_batch_2','HTTPError','http_429','review_batch_1','2026-10-02T01:45:00Z'))
        self.app.close()
        with patch.dict(os.environ,{'GITHUB_RUN_ID':'next-weekly-run'}),patch('weekly_automation.replenish_unique_candidates') as discover:
            result=run(self.root,self.now,self.producer,persist=False)
        discover.assert_not_called()
        self.assertEqual((result['completed'],result['failed']), (14,0))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],1)
        self.assertEqual([r['project_id'] for r in self.app.db.execute('SELECT project_id FROM weekly_slots ORDER BY ordinal')],self.ids)
    def test_provider_attempts_are_bounded_per_run_and_reset_only_for_a_new_run(self):
        from model_adapter import AIUnavailable
        plan=create_plan(self.app,self.ids,self.now);self.app.close();calls=[]
        def fail(app,pid,now,auto_approve,automated):
            calls.append(pid)
            if pid!=self.ids[0]:return self.producer(app,pid,now,auto_approve,automated)
            app.production_progress={'stage':'review_batch_2','last_successful_stage':'review_batch_1'}
            raise AIUnavailable('http_429','HTTPError')
        with patch.dict(os.environ,{'GITHUB_RUN_ID':'failed-weekly-run'}),patch('weekly_automation.replenish_unique_candidates') as discover:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError,'provider_recovery_attempts_exhausted:http_429'):
                    run(self.root,self.now,fail,persist=False)
        self.assertEqual(calls,[self.ids[0],self.ids[0],*self.ids[1:]]);discover.assert_not_called()
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        failure=self.app.db.execute('SELECT * FROM weekly_slot_failures').fetchone()
        self.assertEqual((failure['candidate_attempts'],failure['attempt_run_id'],failure['last_successful_stage']),
                         (2,'failed-weekly-run','review_batch_1'))
        self.app.close()
        with patch.dict(os.environ,{'GITHUB_RUN_ID':'recovered-weekly-run'}):
            result=run(self.root,self.now,self.producer,persist=False)
        self.assertEqual((result['completed'],result['failed']), (14,0))
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_transient_resume_exhaustion_does_not_replace_a_qualified_project(self):
        from model_adapter import AIUnavailable
        create_plan(self.app,self.ids,self.now);self.app.close();calls=[]
        def exhausted(app,pid,now,auto_approve,automated):
            calls.append(pid)
            if pid!=self.ids[0]:return self.producer(app,pid,now,auto_approve,automated)
            raise AIUnavailable('transient_resume_attempts_exhausted')
        with patch('weekly_automation.replenish_unique_candidates') as discover:
            with self.assertRaisesRegex(RuntimeError,'provider_recovery_attempts_exhausted:transient_resume_attempts_exhausted'):
                run(self.root,self.now,exhausted,persist=False)
        self.assertEqual(calls,[self.ids[0],self.ids[0],*self.ids[1:]]);discover.assert_not_called()
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_projection_reports_auto_repairing_and_repaired_slots(self):
        plan=create_plan(self.app,self.ids,self.now)
        for ordinal,state in ((0,'retrying'),(1,'completed')):
            slot=self.app.db.execute('SELECT day,role FROM weekly_slots WHERE plan_id=? AND ordinal=?',(plan,ordinal)).fetchone()
            self.app.event('weekly_slot_auto_recovery',{'plan_id':plan,'day':slot['day'],'role':slot['role'],'state':state})
        self.app.db.commit()
        value,_=projection(self.root/'live_ai','local')
        self.assertEqual((value['weekly_plan']['plan']['auto_repairing_slots'],value['weekly_plan']['plan']['auto_repaired_slots']),(1,1))
    def test_recovery_runs_only_named_recoverable_slots_as_manual(self):
        plan=create_plan(self.app,self.ids,self.now)
        self.app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(plan,))
        self.app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=?',(plan,));self.app.db.commit()
        expected=[r['project_id'] for r in self.app.db.execute('SELECT project_id FROM weekly_slots WHERE plan_id=? AND ordinal IN (1,6) ORDER BY ordinal',(plan,))]
        self.app.close()
        calls=[]
        def producer(app,pid,now,auto_approve,automated):
            calls.append((pid,auto_approve,automated))
            return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'needs_approval'}
        result=run(self.root,self.now,producer,persist=False,recovery=True,plan_id=plan,slot_numbers=[2,7])
        self.assertEqual([x[0] for x in calls],expected)
        self.assertTrue(all(not auto_approve and not automated for _,auto_approve,automated in calls))
        self.assertEqual((result['completed'],result['failed']), (2,12))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        statuses=[r['status'] for r in self.app.db.execute('SELECT status FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(plan,))]
        self.assertEqual(statuses[1],'needs_approval');self.assertEqual(statuses[6],'needs_approval')
        self.assertEqual(sum(s=='recoverable' for s in statuses),12)
    def test_recovery_rejects_slots_not_already_recoverable(self):
        plan=create_plan(self.app,self.ids,self.now);self.app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(plan,));self.app.db.commit();self.app.close();calls=[]
        with self.assertRaisesRegex(ValueError,'recovery_slots_not_recoverable'):
            run(self.root,self.now,lambda *args,**kwargs:calls.append(args),persist=False,recovery=True,plan_id=plan,slot_numbers=[1])
        self.assertEqual(calls,[])
    def test_recovery_continues_existing_pending_slots_without_discovery_or_new_plan(self):
        plan=create_plan(self.app,self.ids,self.now)
        self.app.db.execute('UPDATE weekly_plans SET state="recoverable",completed=4,failed=1 WHERE id=?',(plan,))
        self.app.db.execute('UPDATE weekly_slots SET status="production_complete",content_id="MH-existing" WHERE plan_id=? AND ordinal<4',(plan,))
        self.app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=? AND ordinal=4',(plan,))
        self.app.db.commit();self.app.close();calls=[]
        def producer(app,pid,now,auto_approve,automated):
            self.assertFalse(automated);calls.append(pid)
            return {'project_id':pid,'content_id':'MH-'+pid,'status':'production_complete'}
        with patch('weekly_automation.replenish_unique_candidates') as discover:
            result=run(self.root,self.now,producer,persist=False,recovery=True,plan_id=plan,slot_numbers=[5],continue_pending=True,preserve_projects=True)
        discover.assert_not_called();self.assertEqual(calls,self.ids[4:])
        self.assertEqual((result['plan_id'],result['completed'],result['failed']),(plan,14,0))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],1)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots').fetchone()[0],14)
        rows=self.app.db.execute('SELECT project_id,content_id FROM weekly_slots ORDER BY ordinal').fetchall()
        self.assertEqual([row['project_id'] for row in rows],self.ids)
        self.assertTrue(all(row['content_id']=='MH-existing' for row in rows[:4]))
    def test_confirmed_hard_quota_stops_without_retry_or_discovery(self):
        from model_adapter import AIUnavailable
        create_plan(self.app,self.ids,self.now);self.app.close();calls=[]
        def fail(app,pid,now,auto_approve,automated):
            calls.append(pid);raise AIUnavailable('provider_hard_quota:insufficient_quota','HTTPError')
        with patch('weekly_automation.replenish_unique_candidates') as discover:
            with self.assertRaisesRegex(RuntimeError,'provider_hard_quota:insufficient_quota'):
                run(self.root,self.now,fail,persist=False)
        discover.assert_not_called();self.assertEqual(calls,[self.ids[0]])
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_preserved_project_recovery_cannot_discover_replacements(self):
        from model_adapter import AIUnavailable
        plan=create_plan(self.app,self.ids,self.now)
        self.app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(plan,))
        self.app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=? AND ordinal=0',(plan,))
        self.app.db.commit();self.app.close()
        def fail(*args,**kwargs):raise AIUnavailable('invalid_independent_review')
        with patch('weekly_automation.replenish_unique_candidates') as discover:
            with self.assertRaisesRegex(RuntimeError,'existing_project_recovery_attempts_exhausted:invalid_independent_review'):
                run(self.root,self.now,fail,persist=False,recovery=True,plan_id=plan,slot_numbers=[1],preserve_projects=True)
        discover.assert_not_called()
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_preserved_project_failure_does_not_stop_other_existing_pending_slots(self):
        from model_adapter import AIUnavailable
        plan=create_plan(self.app,self.ids,self.now)
        self.app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(plan,))
        self.app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=? AND ordinal=0',(plan,))
        self.app.db.commit();self.app.close();calls=[]
        def producer(app,pid,now,auto_approve,automated):
            calls.append(pid)
            if pid==self.ids[0]:raise AIUnavailable('invalid_decision')
            return {'project_id':pid,'content_id':'MH-'+pid,'status':'production_complete'}
        with patch('weekly_automation.replacement_candidate') as replace,patch('weekly_automation.replenish_unique_candidates') as discover:
            with self.assertRaisesRegex(RuntimeError,'existing_project_recovery_attempts_exhausted:invalid_decision'):
                run(self.root,self.now,producer,persist=False,recovery=True,plan_id=plan,slot_numbers=[1],continue_pending=True,preserve_projects=True)
        replace.assert_not_called();discover.assert_not_called()
        self.assertEqual(calls,[self.ids[0],self.ids[0],*self.ids[1:]])
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        slots=self.app.db.execute('SELECT project_id,status FROM weekly_slots ORDER BY ordinal').fetchall()
        self.assertEqual([row['project_id'] for row in slots],self.ids)
        self.assertEqual([row['status'] for row in slots],['recoverable']+['production_complete']*13)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],1)
    def test_content_recovery_reuses_only_selected_completed_slots(self):
        plan=create_plan(self.app,self.ids,self.now)
        self.app.db.execute('UPDATE weekly_plans SET state="production_complete" WHERE id=?',(plan,))
        self.app.db.execute('UPDATE weekly_slots SET status="production_complete",content_id="MH-existing" WHERE plan_id=?',(plan,))
        self.app.db.commit();self.app.close();seen=[]
        def producer(app,pid,now,auto_approve,automated):
            seen.append((app.content_recovery_mode,app.weekly_slot_context['content_id'],pid,automated))
            return {'project_id':pid,'content_id':app.weekly_slot_context['content_id'],'status':'production_complete'}
        result=run(self.root,self.now,producer,persist=False,recovery=True,content_recovery=True,plan_id=plan,slot_numbers=[2,9])
        self.assertEqual(len(seen),2);self.assertTrue(all(x[0] and x[1]=='MH-existing' and not x[3] for x in seen))
        self.assertEqual((result['plan_id'],result['state'],result['completed'],result['failed']),(plan,'production_complete',14,0))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_plans').fetchone()[0],1)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM weekly_slots WHERE plan_id=? AND content_id="MH-existing" AND status="production_complete"',(plan,)).fetchone()[0],14)
    def test_manual_weekly_run_uses_manual_scope_without_changing_slot_selection(self):
        plan=create_plan(self.app,self.ids,self.now);self.app.close();calls=[]
        def producer(app,pid,now,auto_approve,automated):
            calls.append((pid,automated));return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'needs_approval'}
        result=run(self.root,self.now,producer,persist=False,manual_run=True)
        self.assertEqual(len(calls),14);self.assertTrue(all(not automated for _,automated in calls))
        self.assertEqual(result['plan_id'],plan)
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_manual_weekly_mode_rejects_unconfirmed_github_invocation(self):
        plan=create_plan(self.app,self.ids,self.now);self.app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(plan,));self.app.db.commit();self.app.close()
        with patch.dict(os.environ,{'GITHUB_ACTIONS':'true','GITHUB_EVENT_NAME':'schedule','MEIHUA_MANUAL_RUN_ENABLED':'false'}):
            with self.assertRaisesRegex(ValueError,'manual_run_requires_explicit_dispatch'):
                run(self.root,self.now,self.producer,persist=False,manual_run=True)
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_recovery_persists_stage_and_safe_exception_details(self):
        from model_adapter import AIUnavailable
        plan=create_plan(self.app,self.ids,self.now)
        self.app.db.execute('UPDATE weekly_plans SET state="recoverable" WHERE id=?',(plan,))
        self.app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=?',(plan,));self.app.db.commit();self.app.close()
        def fail(app,pid,now,auto_approve,automated):
            app.production_progress={'stage':'compose_validation','last_successful_stage':'visual_analysis_batch_2'}
            raise AIUnavailable('invalid_confidence','JSONDecodeError')
        with patch('weekly_automation.replenish_unique_candidates',return_value=[]):
            with self.assertRaisesRegex(RuntimeError,'weekly_auto_recovery_blocked:insufficient_unique_replacement_inventory'):
                run(self.root,self.now,fail,persist=False,recovery=True,plan_id=plan,slot_numbers=[1])
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        row=self.app.db.execute('SELECT * FROM weekly_slot_failures WHERE plan_id=?',(plan,)).fetchone()
        self.assertEqual((row['stage'],row['exception_type'],row['message'],row['last_successful_stage']),
                         ('compose_validation','JSONDecodeError','invalid_confidence','visual_analysis_batch_2'))
        self.assertEqual(row['candidate_attempts'],2)
        self.assertEqual(failure_message(RuntimeError('Bearer abc123 api_key=private')),'Bearer [redacted] api_key=[redacted]')
    def test_rights_pending_is_a_completed_internal_weekly_slot(self):
        create_plan(self.app,self.ids,self.now);self.app.close()
        def producer(app,pid,now,auto_approve,automated):
            return {'project_id':pid,'content_id':'MH-'+pid.upper(),'status':'rights_pending','rights_status':'rights_pending'}
        result=run(self.root,self.now,producer,persist=False)
        self.assertEqual((result['state'],result['completed'],result['failed']),('production_complete',14,0))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
        self.assertEqual(self.app.db.execute("SELECT COUNT(*) FROM weekly_slots WHERE status='rights_pending'").fetchone()[0],14)
    def test_thirty_calls_per_day_finishes_before_monday(self):
        friday=datetime(2026,9,18,1,0,tzinfo=timezone.utc)
        create_plan(self.app,self.ids,friday);self.app.close();used={}
        def capped(app,pid,now,auto_approve,automated):
            day=now.astimezone(__import__('zoneinfo').ZoneInfo('Asia/Shanghai')).date().isoformat()
            if used.get(day,0)+5>30:raise RuntimeError('daily_call_limit')
            used[day]=used.get(day,0)+5
            return self.producer(app,pid,now,auto_approve,automated)
        with self.assertRaisesRegex(RuntimeError,'weekly_auto_recovery_blocked:daily_call_limit'):
            run(self.root,friday,capped,persist=False)
        self.assertEqual(used['2026-09-18'],30)
        saturday=datetime(2026,9,19,1,0,tzinfo=timezone.utc)
        with self.assertRaisesRegex(RuntimeError,'weekly_auto_recovery_blocked:daily_call_limit'):
            run(self.root,saturday,capped,persist=False)
        app=__import__('live_ai_dry_run').PreparationRuntime(self.root/'live_ai')
        roles=[r['role'] for r in app.db.execute("SELECT role FROM weekly_slots WHERE status='needs_approval' ORDER BY ordinal")]
        self.assertEqual(app.db.execute('SELECT completed FROM weekly_plans').fetchone()[0],12)
        app.close();self.assertEqual(roles[:7],['primary']*7)
        sunday=datetime(2026,9,20,1,0,tzinfo=timezone.utc)
        final=run(self.root,sunday,capped,persist=False);self.assertEqual((final['state'],final['completed'],used['2026-09-20']),('production_complete',14,10))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_swap_changes_roles_without_regeneration(self):
        plan=create_plan(self.app,self.ids,self.now);day=next_monday(self.now).isoformat()
        before={r['role']:r['project_id'] for r in self.app.db.execute('SELECT role,project_id FROM weekly_slots WHERE plan_id=? AND day=?',(plan,day))}
        swap(self.app,plan,day)
        after={r['role']:r['project_id'] for r in self.app.db.execute('SELECT role,project_id FROM weekly_slots WHERE plan_id=? AND day=?',(plan,day))}
        self.assertEqual(after['primary'],before['backup']);self.assertEqual(after['backup'],before['primary'])
    def test_autonomy_off_pauses_between_slots_without_losing_checkpoint(self):
        create_plan(self.app,self.ids,self.now);self.app.close();calls=[]
        def producer(app,pid,now,auto_approve,automated):calls.append(pid);return {'project_id':pid,'content_id':'MH-'+pid,'status':'needs_approval'}
        states=iter([{'autonomous_operation':True},{'autonomous_operation':False}])
        def admission(ai=False,autonomous=False):
            if not next(states)['autonomous_operation']:raise RuntimeError('cloud_autonomy_disabled')
        with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}),patch('cloud_control_gate.admit',side_effect=admission):
            result=run(self.root,self.now,producer,persist=False)
        self.assertEqual(result['state'],'paused');self.assertEqual(result['completed'],1);self.assertEqual(len(calls),1)
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_scheduler_to_durable_projection_mock_chain(self):
        create_plan(self.app,self.ids,self.now);self.app.close()
        result=run(self.root,self.now,self.producer,persist=False);self.assertEqual(result['completed'],14)
        # Exercise the production namespace/export path with a deterministic
        # producer; no provider request is made by this test.
        import sqlite3,json
        db=sqlite3.connect(self.root/'live_ai/content.sqlite')
        with db:db.execute('UPDATE settings SET value=? WHERE key="environment"',(json.dumps('production'),))
        db.close()
        payload=export_state(self.root);restored=self.root/'restored';restore_state(payload,restored)
        research=restored/'research';research.mkdir();(research/'control-center-business-state.json').write_text(__import__('json').dumps(payload),encoding='utf-8')
        view,_=projection(restored,'cloud')
        self.assertEqual(len(view['weekly_plan']['slots']),14)
        self.assertEqual(view['weekly_plan']['plan']['state'],'production_complete')
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_no_codex_survival_across_failure_and_next_week(self):
        first=create_plan(self.app,self.ids,self.now);self.app.close();attempts={}
        def transient(app,pid,now,auto_approve,automated):
            attempts[pid]=attempts.get(pid,0)+1
            if pid==self.ids[0] and attempts[pid]==1:raise TimeoutError('provider_timeout')
            return self.producer(app,pid,now,auto_approve,automated)
        interrupted=run(self.root,self.now,transient,persist=False)
        self.assertEqual((interrupted['state'],interrupted['completed'],interrupted['failed'],interrupted['auto_repaired_slots']),('production_complete',14,0,1))
        self.assertEqual(attempts[self.ids[0]],2)
        recovered=run(self.root,self.now+__import__('datetime').timedelta(days=1),transient,persist=False)
        self.assertEqual(recovered['state'],'no_active_plan')
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai');second_now=self.now+__import__('datetime').timedelta(days=7)
        next_ids=[f'new-week-{i:02}' for i in range(14)]
        second=create_plan(self.app,next_ids,second_now)
        self.assertNotEqual(first,second);self.app.close()
        next_week=run(self.root,second_now,self.producer,persist=False)
        self.assertEqual((next_week['state'],next_week['completed']),('production_complete',14))
        self.app=PreparationRuntime(self.root/'live_ai')

if __name__=='__main__':unittest.main()
