import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from fixtures import init_mock
from content_os import dump
from learning import schema,sync,context,SQLiteMetadataIndex,create_experiment,assign,evaluate,transition,version_definition,review_all
from persistence import export_state,restore_state,FilesystemStore
from public_assets import restrict_source,ingest,DEFAULT


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.app=init_mock(self.root/'host',count=2)
    def tearDown(self):self.app.close();self.tmp.cleanup()
    def test_no_real_memory_from_drafts(self):
        sync(self.app);self.assertEqual(context(self.app)['evidence_status'],'insufficient_data')
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM content_memory').fetchone()[0],0)
    def test_mock_index_scoped(self):
        sync(self.app)
        self.assertTrue(SQLiteMetadataIndex(self.app).search(kind='asset'))
        self.app.environment='production'
        self.assertEqual(SQLiteMetadataIndex(self.app).search(kind='asset'),[])
    def test_semantic_facets_not_filename(self):
        a=self.app.rows('assets')[0];a['data']['materials']=['stone']
        with self.app.db:self.app.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(a['data']),a['id']))
        sync(self.app)
        self.assertTrue(SQLiteMetadataIndex(self.app).search(filters={'materials':'stone'}))
        self.assertEqual(SQLiteMetadataIndex(self.app).search(filters={'materials':'unlisted'}),[])
    def test_version_immutable(self):
        v1=version_definition(self.app,'prompt',{'text':'a'})
        self.assertEqual(v1,version_definition(self.app,'prompt',{'text':'a'}))
        self.assertNotEqual(v1,version_definition(self.app,'prompt',{'text':'b'}))
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM definition_versions WHERE kind="prompt"').fetchone()[0],2)
    def test_empty_experiment_cannot_activate(self):
        eid=create_experiment(self.app,'cover test','cover_type','douyin',['a','b'])
        record=evaluate(self.app,eid)
        self.assertEqual(record['confidence'],'insufficient_data')
        with self.assertRaises(ValueError):transition(self.app,eid,'active','user','test')
    def test_evaluation_idempotent(self):
        eid=create_experiment(self.app,'test','image_count','douyin',['a','b'])
        self.assertEqual(evaluate(self.app,eid)['version'],evaluate(self.app,eid)['version'])
    def test_strategy_status_versions(self):
        eid=create_experiment(self.app,'test','image_count','douyin',['a','b'])
        r=transition(self.app,eid,'rejected','user','insufficient basis')
        self.assertEqual(r['version'],2)
        self.assertEqual(evaluate(self.app,eid)['status'],'rejected')
        self.assertEqual(transition(self.app,eid,'testing','user','reopen')['version'],3)
    def test_mock_experiment_not_visible_in_production(self):
        eid=create_experiment(self.app,'test','image_count','douyin',['a','b'])
        self.app.environment='production'
        with self.assertRaises(ValueError):evaluate(self.app,eid)
        self.assertEqual(context(self.app)['experiments'],[])
    def test_invalid_design(self):
        with self.assertRaises(ValueError):create_experiment(self.app,'test','invented','douyin',['a','b'])
        with self.assertRaises(ValueError):create_experiment(self.app,'test','image_count','douyin',['a','b'],1)
    def test_assignment_requires_scheduled_job(self):
        eid=create_experiment(self.app,'test','image_count','douyin',['a','b'])
        with self.assertRaises(ValueError):assign(self.app,eid,999,'a')
    def test_receipts_snapshots_experiment_and_retrieval(self):
        app=init_mock(self.root/'experiment',count=8)
        try:
            now=datetime.now(timezone.utc)
            app.prepare(now)
            jobs=app.db.execute('SELECT * FROM publish_jobs WHERE platform="douyin" ORDER BY id').fetchall()
            self.assertEqual(len(jobs),8)
            eid=create_experiment(app,'cover evidence','cover_type','douyin',['control','candidate'])
            for i,j in enumerate(jobs):assign(app,eid,j['id'],'control' if i<4 else 'candidate')
            app.publish_due(now+timedelta(days=16))
            from analytics import collect
            collect(app,now+timedelta(days=23))
            r=evaluate(app,eid)
            self.assertEqual(r['sample_size'],8)
            self.assertEqual(r['evidence_status'],'eligible_for_review')
            self.assertEqual(r['status'],'testing')
            transition(app,eid,'active','test-operator','eight prospectively assigned Mock samples')
            self.assertTrue(context(app)['history'])
            self.assertEqual(context(app)['strategy_memory'][0]['status'],'active')
            with self.assertRaises(ValueError):assign(app,eid,jobs[0]['id'],'candidate')
            app.environment='production'
            self.assertEqual(context(app)['history'],[])
            self.assertEqual(context(app)['strategy_memory'],[])
        finally:app.close()
    def test_mock_analytics_cannot_create_real_hypothesis(self):
        self.app.environment='production'
        (self.app.root/'analytics_report.json').write_text(json.dumps({'environment':'mock','comparisons':[{'qualified':True}]}))
        self.assertEqual(review_all(self.app),[])
    def test_takedown_overrides_public_test(self):
        self.app.config['public_source_test_mode']=True
        cid=self.app.generate('villa-dr')
        restrict_source(self.app,'https://jumaarchitects.be/en/projects/villa-dr','takedown','test request')
        r=self.app.review(cid,'douyin',False)
        self.assertIn('source_restriction',{x['code'] for x in r['hard_blocks']})
        from ai_decision import context as ai_context
        self.assertNotIn('villa-dr',[x['id'] for x in ai_context(self.app)['eligible_projects']])
    def test_explicit_page_restriction(self):
        class Client:
            def get(self,url,*args):return url,'text/html',b'<h1>Example</h1><p>No commercial use</p>'
        self.assertEqual(ingest(self.app,Client(),'https://example.com/project',DEFAULT)['status'],'restricted_source')
    def production_bundle(self):
        # Snapshot fixture uses an isolated host and never touches real account data.
        with self.app.db:self.app.db.execute('UPDATE settings SET value=? WHERE key="environment"',(dump('production'),))
        self.app.environment='production';sync(self.app)
        return export_state(self.app.root)
    def test_portable_restore_without_artifact(self):
        payload=self.production_bundle();target=self.root/'restored'
        restore_state(payload,target)
        self.assertEqual(export_state(target)['sha256'],payload['sha256'])
        self.assertFalse((target/'media').exists() and list((target/'media').iterdir()))
    def test_legacy_production_without_environment_setting(self):
        with self.app.db:self.app.db.execute('DELETE FROM settings WHERE key="environment"')
        payload=export_state(self.app.root)
        restore_state(payload,self.root/'legacy-restore')
        self.assertEqual(export_state(self.root/'legacy-restore')['sha256'],payload['sha256'])
    def test_atomic_filesystem_adapter(self):
        payload=self.production_bundle();store=FilesystemStore(self.root/'persistent'/'state.json')
        store.save(payload);self.assertEqual(store.load(),payload)
    def test_corrupt_restore_rejected(self):
        payload=self.production_bundle();payload['sha256']='bad'
        with self.assertRaises(ValueError):restore_state(payload,self.root/'restore')
    def test_secret_never_exported(self):
        self.app.config_path.write_text(json.dumps({'AI_API_KEY':'secret-value-for-test'}))
        with self.assertRaises(ValueError):self.production_bundle()
    def test_cross_environment_export_rejected(self):
        with self.assertRaises(ValueError):export_state(self.app.root)
    def test_cross_environment_restore_rejected(self):
        payload=self.production_bundle();other=init_mock(self.root/'other',count=0);other.close()
        with self.assertRaises(ValueError):restore_state(payload,self.root/'other')


if __name__=='__main__':unittest.main()
