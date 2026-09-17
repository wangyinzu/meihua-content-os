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
        rows=self.app.db.execute('SELECT day,role FROM weekly_slots WHERE plan_id=?',(plan,)).fetchall()
        self.assertEqual(len(rows),14);self.assertEqual(len({r['day'] for r in rows}),7)
        self.assertTrue(all({x['role'] for x in rows if x['day']==d}=={'primary','backup'} for d in {r['day'] for r in rows}))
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
