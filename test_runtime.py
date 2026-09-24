import copy
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from fixtures import init_mock
from pipeline import Runtime,iso
from adapters import MockAdapter,OfficialAdapter,PendingIntegration,Receipt
from analytics import collect,analyze,save_snapshot
from operations import backup,restore,verify_backup,acquire,release,LeaseBusy,readiness
from runner import tick
from content_os import dump


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'sandbox'
        self.app=init_mock(self.root,count=2)
        self.now=datetime(2026,9,16,2,0,tzinfo=timezone.utc)
    def tearDown(self):self.app.close();self.tmp.cleanup()
    def job(self,platform='douyin',scenario='success'):
        self.app.clock=self.now;cid=self.app.generate('mock-01')
        self.app.approve(cid,platform,'MOCK_TEST')
        j=self.app.enqueue(cid,platform,self.now)
        self.app.adapter_cache[platform]=MockAdapter(self.root,platform,scenario)
        return j,cid
    def state(self,j):return self.app.db.execute('SELECT state FROM publish_jobs WHERE id=?',(j,)).fetchone()[0]
    def test_real_project_stays_blocked_inside_mock(self):
        cid=self.app.generate('villa-dr')
        review=self.app.review(cid,'douyin')
        self.assertEqual(review['rights_status'],'rights_pending')
        self.assertEqual(review['status'],'blocked')
        with self.assertRaises(ValueError):self.app.approve(cid,'douyin','MOCK_TEST')
        self.assertEqual(self.app.review(cid,'douyin')['rights_status'],'rights_pending')
        self.assertTrue(all(x['data']['status']=='unknown' for x in self.app.rows('licenses') if x['project_id']=='villa-dr'))
    def test_mock_never_becomes_real_ready(self):
        cid=self.app.generate('mock-01');r=self.app.approve(cid,'douyin','MOCK_TEST')
        self.assertEqual(r['status'],'ready_for_mock')
        self.assertEqual(r['rights_result'],'simulation_only_not_a_license')
    def test_fixture_cannot_enter_production(self):
        self.app.environment='production'
        cid=self.app.generate('mock-01')
        review=self.app.review(cid,'douyin')
        self.assertEqual(review['status'],'blocked')
        self.assertEqual(review['rights_status'],'rights_pending')

    def test_preparation_runtime_completes_internal_review_without_clearing_rights(self):
        from live_ai_dry_run import PreparationRuntime
        cid=self.app.generate('mock-01');self.app.close()
        self.app=PreparationRuntime(self.root)
        review=self.app.review(cid,'douyin',persist=False)
        self.assertEqual(review['rights_status'],'rights_pending')
        self.assertEqual(review['status'],'rights_pending')
        self.assertEqual(review['internal_production_status'],'complete')
        self.assertFalse(review['publication_allowed'])
        with self.assertRaises(ValueError):self.app.begin_manual(cid,'douyin')
    def test_official_adapter_is_explicitly_unimplemented(self):
        a=OfficialAdapter('douyin')
        self.assertEqual(a.capabilities()['status'],'pending_integration')
        with self.assertRaises(PendingIntegration):a.submit('x',{},iso(self.now))
    def test_mock_rejects_third_party_payload(self):
        a=self.app.adapter('douyin')
        with self.assertRaises(ValueError):a.submit('x',{'environment':'mock','asset_origin':'third_party'},iso(self.now))
    def test_publish_success_writes_history(self):
        j,cid=self.job();self.app.publish_due(self.now)
        self.assertEqual(self.state(j),'published')
        self.assertTrue(self.app.db.execute('SELECT 1 FROM history WHERE id=?',('runtime-'+str(j),)).fetchone())
    def test_duplicate_tick_cannot_publish_twice(self):
        j,cid=self.job();self.app.publish_due(self.now);self.app.publish_due(self.now)
        self.assertEqual(self.app.adapter('douyin').db.execute('SELECT COUNT(*) FROM remote_posts').fetchone()[0],1)
        self.assertEqual(self.app.enqueue(cid,'douyin',self.now),j)
    def test_cross_platform_independent(self):
        j,_=self.job();k,_=self.job('xiaohongshu','fail_always')
        self.app.publish_due(self.now)
        self.assertEqual(self.state(j),'published');self.assertEqual(self.state(k),'retry_wait')
    def test_timeout_after_accept_reconciles_without_resubmit(self):
        j,_=self.job(scenario='timeout_after_once');self.app.publish_due(self.now)
        self.assertEqual(self.state(j),'unknown')
        self.app.publish_due(self.now+timedelta(seconds=1));self.assertEqual(self.state(j),'published')
        self.assertEqual(self.app.adapter('douyin').db.execute('SELECT attempts FROM calls').fetchone()[0],1)
    def test_unknown_absent_requires_lookup_then_same_key_retry(self):
        j,_=self.job(scenario='timeout_before_once');self.app.publish_due(self.now)
        self.assertEqual(self.state(j),'unknown')
        self.app.publish_due(self.now+timedelta(seconds=1));self.assertEqual(self.state(j),'retry_wait')
        self.app.publish_due(self.now+timedelta(seconds=62));self.assertEqual(self.state(j),'published')
    def test_query_failure_never_blindly_retries(self):
        j,_=self.job(scenario='timeout_after_once');self.app.publish_due(self.now)
        self.app.adapter('douyin').scenario='query_unavailable'
        self.app.publish_due(self.now+timedelta(days=1))
        self.assertEqual(self.state(j),'unknown')
        self.assertEqual(self.app.adapter('douyin').db.execute('SELECT attempts FROM calls').fetchone()[0],1)
    def test_retry_limit_and_backoff(self):
        j,_=self.job(scenario='fail_always');self.app.publish_due(self.now)
        self.app.publish_due(self.now+timedelta(seconds=20))
        self.assertEqual(self.app.db.execute('SELECT attempts FROM publish_jobs WHERE id=?',(j,)).fetchone()[0],1)
        self.app.publish_due(self.now+timedelta(seconds=61));self.app.publish_due(self.now+timedelta(seconds=182))
        self.assertEqual(self.state(j),'failed')
    def test_pending_platform_review(self):
        j,_=self.job(scenario='review_then_publish');self.app.publish_due(self.now)
        self.assertEqual(self.state(j),'platform_review')
        self.app.publish_due(self.now+timedelta(seconds=1));self.assertEqual(self.state(j),'published')
    def test_crash_lease_moves_to_unknown_then_checks_receipt(self):
        j,cid=self.job()
        row=self.app.db.execute('SELECT * FROM publish_jobs WHERE id=?',(j,)).fetchone()
        payload={'environment':'mock','asset_origin':'generated_test_fixture','content':self.app.latest(cid,'douyin')['data'],'binding':row['binding']}
        self.app.adapter('douyin').submit(row['idempotency_key'],payload,iso(self.now))
        with self.app.db:self.app.db.execute('UPDATE publish_jobs SET state="submitting",lease_until=? WHERE id=?',(iso(self.now),j))
        self.app.publish_due(self.now+timedelta(seconds=1));self.assertEqual(self.state(j),'published')
    def test_edit_invalidates_scheduled_job(self):
        j,cid=self.job();d=copy.deepcopy(self.app.latest(cid,'douyin')['data']);d['body']+='新事实未经核验'
        self.app.add_revision(cid,'douyin',d);self.app.publish_due(self.now)
        self.assertEqual(self.state(j),'blocked')
        self.assertEqual(self.app.adapter('douyin').db.execute('SELECT COUNT(*) FROM remote_posts').fetchone()[0],0)
    def test_fact_value_change_blocks(self):
        j,cid=self.job()
        with self.app.db:
            r=self.app.db.execute('SELECT data FROM facts WHERE id="mock-01:o1"').fetchone();d=json.loads(r[0]);d['value']='实际不同'
            self.app.db.execute('UPDATE facts SET data=? WHERE id="mock-01:o1"',(dump(d),))
        self.app.publish_due(self.now);self.assertEqual(self.state(j),'blocked')
    def test_pause_prevents_submit_and_resume_works(self):
        j,_=self.job();self.app.pause(True);self.app.publish_due(self.now)
        self.assertEqual(self.state(j),'scheduled')
        self.app.pause(False);self.app.publish_due(self.now);self.assertEqual(self.state(j),'published')
    def test_cancel_prevents_publish(self):
        j,_=self.job();self.app.cancel(j,self.now);self.app.publish_due(self.now);self.assertEqual(self.state(j),'cancelled')
    def test_plan14_and7_configurable(self):
        self.app.clock=self.now;self.app.plan();self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM queue').fetchone()[0],14)
        self.app.plan(horizon=7);self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM queue').fetchone()[0],14)
    def test_human_approval_mode_does_not_autoconfirm(self):
        self.app.config['autonomy']='human_approval';self.app.prepare(self.now)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0],0)
    def test_high_risk_requires_human_even_mock(self):
        p=next(x for x in self.app.rows('projects') if x['id']=='mock-01');p['data']['risk']='high'
        with self.app.db:self.app.db.execute('UPDATE projects SET data=? WHERE id=?',(dump(p['data']),p['id']))
        self.app.prepare(self.now)
        self.assertFalse(self.app.db.execute('SELECT 1 FROM publish_jobs WHERE content_id="MH-MOCK-01"').fetchone())
    def test_snapshot_schedule_and_null(self):
        j,_=self.job();self.app.publish_due(self.now)
        collect(self.app,self.now+timedelta(hours=23));self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0],0)
        for hours in (24,72,168):collect(self.app,self.now+timedelta(hours=hours))
        rows=self.app.db.execute('SELECT * FROM snapshots').fetchall();self.assertEqual(len(rows),3)
        self.assertTrue(all(json.loads(x['data'])['follows'] is None for x in rows))
        collect(self.app,self.now+timedelta(hours=200));self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0],3)
    def test_late_data_excluded_from_strategy(self):
        j,_=self.job();self.app.publish_due(self.now);collect(self.app,self.now+timedelta(days=10))
        self.assertTrue(all(x[0]=='late' for x in self.app.db.execute('SELECT quality FROM snapshots')))
        self.assertEqual(analyze(self.app,self.now+timedelta(days=10))['sample_count'],0)
    def test_one_post_cannot_change_strategy(self):
        j,_=self.job();self.app.publish_due(self.now);collect(self.app,self.now+timedelta(days=7))
        r=analyze(self.app,self.now+timedelta(days=7));self.assertEqual(r['suggested_weights'],{});self.assertFalse(r['applied'])
    def test_snapshot_rejects_fake_real_source(self):
        j,_=self.job();self.app.publish_due(self.now)
        job=self.app.db.execute('SELECT * FROM publish_jobs WHERE id=?',(j,)).fetchone()
        with self.assertRaises(ValueError):save_snapshot(self.app,job,'24h',{'source':'official'},self.now+timedelta(days=1))
    def test_notice_dedupe_ack(self):
        self.app.notify('x','error','test');self.app.notify('x','error','test')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM notices').fetchone()[0],1)
        self.assertEqual(self.app.db.execute('SELECT count FROM notices').fetchone()[0],2)
    def test_lease_blocks_second_worker(self):
        owner=acquire(self.app,self.now)
        with self.assertRaises(LeaseBusy):acquire(self.app,self.now)
        release(self.app,owner);self.assertTrue(acquire(self.app,self.now))
    def test_backup_restore_pauses_and_preserves_remote_idempotency(self):
        j,_=self.job();self.app.publish_due(self.now)
        b=backup(self.app);verify_backup(b)
        restored=restore(b,Path(self.tmp.name)/'restored');other=Runtime(restored)
        try:
            self.assertTrue(other.setting('paused'))
            self.assertEqual(other.db.execute('SELECT state FROM publish_jobs WHERE id=?',(j,)).fetchone()[0],'published')
            self.assertEqual(other.adapter('douyin').db.execute('SELECT COUNT(*) FROM remote_posts').fetchone()[0],1)
        finally:other.close()
    def test_corrupt_backup_and_overwrite_are_rejected(self):
        b=backup(self.app)
        with self.assertRaises(ValueError):restore(b,self.root)
        (b/'config.json').write_text('{}')
        with self.assertRaises(ValueError):verify_backup(b)
    def test_mock_days_never_qualify_real_stage3(self):
        with self.app.db:
            for i in range(40):self.app.db.execute('INSERT INTO runtime_runs(started_at,status,environment) VALUES(?,?,?)',(iso(self.now+timedelta(days=i)),'ok','mock'))
        self.assertFalse(readiness(self.app)['stage3_allowed']);self.assertEqual(readiness(self.app)['real_consecutive_days'],0)
    def test_tick_creates_status_and_backup(self):
        r=tick(self.app,self.now)
        self.assertEqual(r['environment'],'mock');self.assertTrue((self.root/'status.json').exists());self.assertTrue((self.root/'backups').exists())
    def test_invalid_configuration_rejected(self):
        config=self.app.config|{'horizon_days':90};self.app.config_path.write_text(json.dumps(config))
        with self.assertRaises(ValueError):self.app.reload_config()

    def test_schedule_change_invalidates_existing_approval(self):
        j,_=self.job();self.app.config['platform_times']['douyin']='11:00'
        self.app.publish_due(self.now);self.assertEqual(self.state(j),'blocked')

    def test_backup_restores_inflight_to_unknown_without_retry(self):
        j,_=self.job()
        with self.app.db:self.app.db.execute('UPDATE publish_jobs SET state="submitting",lease_until=? WHERE id=?',(iso(self.now),j))
        b=backup(self.app);target=restore(b,Path(self.tmp.name)/'inflight')
        other=Runtime(target)
        try:
            self.assertTrue(other.setting('paused'))
            self.assertEqual(other.db.execute('SELECT state FROM publish_jobs').fetchone()[0],'unknown')
        finally:other.close()

    def test_strategy_uses_cohort_and_does_not_compound_replay(self):
        app=init_mock(Path(self.tmp.name)/'cohort',count=8)
        try:
            app.clock=self.now
            for i in range(8):
                cid=app.generate(f'mock-{i+1:02}');app.approve(cid,'douyin','MOCK_TEST');app.enqueue(cid,'douyin',self.now)
            app.publish_due(self.now)
            for j in app.db.execute('SELECT * FROM publish_jobs').fetchall():
                n=int(j['content_id'].split('-')[-1])
                data={'source':'mock','views':1000,'exposure':2000,'likes':20,'saves':50 if n%2 else 5,'comments':None,'shares':None,'follows':None,'denominator':'views','definition':'synthetic test cumulative','traffic_type':'synthetic'}
                save_snapshot(app,j,'7d',data,self.now+timedelta(days=7))
            r=analyze(app,self.now+timedelta(days=7));self.assertTrue(r['applied'])
            old=app.setting('strategy_weights');self.assertTrue(all(abs(x)<=.1 for x in old.values()))
            analyze(app,self.now+timedelta(days=7));self.assertEqual(app.setting('strategy_weights'),old)
        finally:app.close()

    def test_near_duplicate_image_blocks(self):
        from fixtures import index_assets
        index_assets(self.app);cid=self.app.generate('mock-01')
        a=next(x for x in self.app.rows('assets') if x['id']=='mock-01-01')
        with self.app.db:self.app.db.execute('INSERT INTO history VALUES(?,?,?)',('near','douyin',dump({'perceptual_hashes':[a['data']['dhash']]})))
        self.assertIn('duplicate',{x['code'] for x in self.app.review(cid,'douyin')['hard_blocks']})

    def test_http_ui_pause_and_csrf_guard(self):
        import threading,re,urllib.request,urllib.parse,urllib.error
        from serve import make_server
        server=make_server(self.root,0);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base=f'http://127.0.0.1:{server.server_port}'
        try:
            page=urllib.request.urlopen(base).read().decode('utf-8');token=re.search('name="token" value="([^"]+)"',page).group(1)
            fields={'token':token,'env':'production','action':'pause'}
            bad=urllib.request.Request(base+'/action',data=urllib.parse.urlencode(fields).encode(),headers={'Origin':'http://untrusted.invalid'})
            with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(bad)
            self.assertEqual(e.exception.code,403)
            good=urllib.request.Request(base+'/action',data=urllib.parse.urlencode(fields).encode(),headers={'Origin':base})
            urllib.request.urlopen(good).read();self.assertTrue(self.app.setting('paused'))
            with self.assertRaises(urllib.error.HTTPError):urllib.request.urlopen(base+'/content.sqlite')
        finally:server.shutdown();server.server_close();thread.join()

    def test_future_simulated_data_not_used_in_earlier_analysis(self):
        j,_=self.job();self.app.publish_due(self.now);collect(self.app,self.now+timedelta(days=7))
        self.assertEqual(analyze(self.app,self.now)['sample_count'],0)

    def test_real_autonomy_cannot_be_enabled_by_config_alone(self):
        self.app.environment='production';self.app.config['autonomy']='exception_only'
        cid=self.app.generate('mock-01')
        self.assertFalse(self.app.auto_approval_allowed(cid,'douyin',{'risk':'low'}))


if __name__=='__main__':unittest.main(verbosity=2)
