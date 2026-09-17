import tempfile,unittest
from datetime import datetime,timezone
from pathlib import Path
from fixtures import init_mock
from weekly_automation import schema,create_plan,create_supply_checkpoint,run,swap,next_monday,active
from persistence import export_state,restore_state
from control_center import projection

class WeeklyAutomationTests(unittest.TestCase):
    def setUp(self):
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
    def test_supply_checkpoint_survives_for_daily_resume(self):
        plan=create_supply_checkpoint(self.app,self.now)
        checkpoint=active(self.app)
        self.assertEqual((checkpoint['id'],checkpoint['state']),(plan,'supplying'))
        create_plan(self.app,self.ids,self.now)
        self.assertEqual(active(self.app)['state'],'producing')
    def test_end_to_end_mock_checkpoint_and_idempotent_resume(self):
        create_plan(self.app,self.ids,self.now);self.app.close()
        result=run(self.root,self.now,self.producer,persist=False)
        self.assertEqual((result['state'],result['completed'],result['failed']),('needs_approval',14,0))
        again=run(self.root,self.now,self.producer,persist=False);self.assertEqual(again['state'],'no_active_plan')
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_thirty_calls_per_day_finishes_before_monday(self):
        friday=datetime(2026,9,18,1,0,tzinfo=timezone.utc)
        create_plan(self.app,self.ids,friday);self.app.close();used={}
        def capped(app,pid,now,auto_approve,automated):
            day=now.astimezone(__import__('zoneinfo').ZoneInfo('Asia/Shanghai')).date().isoformat()
            if used.get(day,0)+5>30:raise RuntimeError('daily_call_limit')
            used[day]=used.get(day,0)+5
            return self.producer(app,pid,now,auto_approve,automated)
        first=run(self.root,friday,capped,persist=False);self.assertEqual((first['completed'],used['2026-09-18']),(6,30))
        saturday=datetime(2026,9,19,1,0,tzinfo=timezone.utc)
        second=run(self.root,saturday,capped,persist=False);self.assertEqual((second['completed'],used['2026-09-19']),(12,30))
        app=__import__('live_ai_dry_run').PreparationRuntime(self.root/'live_ai')
        roles=[r['role'] for r in app.db.execute("SELECT role FROM weekly_slots WHERE status='needs_approval' ORDER BY ordinal")]
        app.close();self.assertEqual(roles[:7],['primary']*7)
        sunday=datetime(2026,9,20,1,0,tzinfo=timezone.utc)
        final=run(self.root,sunday,capped,persist=False);self.assertEqual((final['state'],final['completed'],used['2026-09-20']),('needs_approval',14,10))
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')
    def test_swap_changes_roles_without_regeneration(self):
        plan=create_plan(self.app,self.ids,self.now);day=next_monday(self.now).isoformat()
        before={r['role']:r['project_id'] for r in self.app.db.execute('SELECT role,project_id FROM weekly_slots WHERE plan_id=? AND day=?',(plan,day))}
        swap(self.app,plan,day)
        after={r['role']:r['project_id'] for r in self.app.db.execute('SELECT role,project_id FROM weekly_slots WHERE plan_id=? AND day=?',(plan,day))}
        self.assertEqual(after['primary'],before['backup']);self.assertEqual(after['backup'],before['primary'])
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
        self.assertEqual(view['weekly_plan']['plan']['state'],'needs_approval')
        from live_ai_dry_run import PreparationRuntime
        self.app=PreparationRuntime(self.root/'live_ai')

if __name__=='__main__':unittest.main()
