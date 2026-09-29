"""Safety tests use temporary databases and generated test artwork; never grant rights to third-party pictures."""
import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import date,timedelta
from pathlib import Path
from content_os import OS,ROOT,dump


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        shutil.copytree(ROOT/'media',self.root/'media')
        self.os=OS(self.root)
        self.os.seed(ROOT/'seed.json')
        self.cid=self.os.generate('villa-dr')

    def tearDown(self):
        self.os.close()
        self.temp.cleanup()

    def clear_fixture(self,platform='douyin'):
        """Replace the temporary project's images with freshly generated test artwork."""
        from fixtures import init_mock
        mock=init_mock(self.root/'nine-fixture',count=1)
        fixture=[a for a in mock.rows('assets') if a['project_id']=='mock-01']
        mock.close()
        (self.root/'TEST_ONLY.txt').write_text('Generated synthetic test diagrams only, never third-party authorization.')
        ids=[]
        with self.os.db:
            self.os.db.execute('DELETE FROM assets WHERE project_id=?',('villa-dr',))
            for a in fixture:
                aid='test-'+a['id'];ids.append(aid)
                shutil.copyfile(self.root/'nine-fixture'/a['data']['path'],self.root/a['data']['path'])
                self.os.db.execute('INSERT INTO assets VALUES(?,?,?)',(aid,'villa-dr',dump(a['data'])))
            package={'asset_ids':ids,'image_order':ids,'cover_asset':ids[0],'platform_overrides':{}}
            self.os.db.execute('INSERT OR REPLACE INTO content_visual_packages VALUES(?,?,?)',(self.cid,dump(package),'test-fixture'))
            project=next(p['data'] for p in self.os.rows('projects') if p['id']=='villa-dr')
            for pl in ('douyin','xiaohongshu'):
                d=self.os.latest(self.cid,pl)['data'];d.update(asset_ids=ids,cover_asset=ids[0])
                project['template'][pl]=d;self.os.add_revision(self.cid,pl,d)
            self.os.db.execute('UPDATE projects SET data=? WHERE id=?',(dump(project),'villa-dr'))
        row=next(r for r in self.os.rows('licenses') if r['project_id']=='villa-dr')
        d=row['data']|{'asset_ids':ids,'status':'owned','licensor':'GENERATED_TEST_ARTWORK','verified_by':'TEST_SETUP','evidence_file':'TEST_ONLY.txt','platforms':[platform],'commercial':True,'public_distribution':True,'terms_compatible':True,'valid_from':'2020-01-01','expires_at':'2099-12-31'}
        with self.os.db:
            self.os.db.execute('UPDATE licenses SET data=? WHERE id=?',(dump(d),row['id']))
            a=self.os.account(platform)|{'history_verified':True,'platform_rules_verified':True}
            self.os.db.execute('UPDATE accounts SET data=? WHERE platform=?',(dump(a),platform))

    def test_villa_dr_is_internal_candidate_but_rights_pending(self):
        for p in ('douyin','xiaohongshu'):
            review=self.os.review(self.cid,p)
            self.assertEqual(review['rights_status'],'rights_pending')
            self.assertNotIn('rights',{x['code'] for x in review['hard_blocks']})
        self.assertEqual(self.os.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],0)

    def test_platform_copy_revisions_share_one_persisted_visual_package(self):
        ids=self.os.latest(self.cid,'douyin')['data']['asset_ids']
        package=self.os.db.execute('SELECT data FROM content_visual_packages WHERE content_id=?',(self.cid,)).fetchone()
        self.assertIsNotNone(package)
        for platform in ('douyin','xiaohongshu'):
            stored=json.loads(self.os.db.execute(
                'SELECT data FROM revisions WHERE content_id=? AND platform=? ORDER BY version DESC LIMIT 1',(self.cid,platform)).fetchone()['data'])
            self.assertNotIn('asset_ids',stored)
            self.assertNotIn('cover_asset',stored)
            self.assertEqual(self.os.latest(self.cid,platform)['data']['asset_ids'],ids)
        xhs=self.os.latest(self.cid,'xiaohongshu')['data']
        xhs['asset_ids']=list(reversed(ids));xhs['image_order']=list(reversed(ids));xhs['cover_asset']=ids[-1]
        with self.assertRaisesRegex(ValueError,'shared_visual_package_mismatch'):
            self.os.add_revision(self.cid,'xiaohongshu',xhs)
        self.os.add_revision(self.cid,'xiaohongshu',xhs|{'platform_visual_override':True})
        self.assertEqual(self.os.visual_package(self.cid)['platform_overrides']['xiaohongshu']['image_order'],list(reversed(ids)))

    def test_final_shared_visual_package_can_be_narrowed_before_platform_revision_persistence(self):
        current=self.os.visual_package(self.cid)
        ids=current['asset_ids'][:9]
        package={'asset_ids':ids,'image_order':ids,'cover_asset':ids[0],'platform_overrides':{}}
        self.os.finalize_visual_package(self.cid,package)
        for platform in ('douyin','xiaohongshu'):
            draft=self.os.latest(self.cid,platform)['data']
            draft.update(asset_ids=ids,image_order=ids,cover_asset=ids[0])
            self.os.add_revision(self.cid,platform,draft)
        self.assertEqual(self.os.visual_package(self.cid),package)
        self.assertEqual(self.os.latest(self.cid,'douyin')['data']['asset_ids'],ids)
        self.assertEqual(self.os.latest(self.cid,'xiaohongshu')['data']['asset_ids'],ids)

    def test_no_watermark_is_not_permission(self):
        self.assertTrue(all(a['data']['watermark']=='none_observed' for a in self.os.rows('assets')))
        self.assertEqual(self.os.review(self.cid,'douyin')['rights_status'],'rights_pending')
        with self.assertRaises(ValueError):self.os.begin_manual(self.cid,'douyin')

    def test_authorization_platform_scope(self):
        self.clear_fixture()
        self.assertEqual(self.os.review(self.cid,'douyin')['status'],'rights_pending')
        self.assertEqual(self.os.review(self.cid,'xiaohongshu')['status'],'blocked')

    def test_expired_license(self):
        self.clear_fixture()
        review=self.os.review(self.cid,'douyin',today=date(2100,1,1))
        self.assertEqual(review['status'],'rights_pending')
        self.assertEqual(review['license_evidence_status'],'not_verified')

    def test_missing_license_evidence(self):
        self.clear_fixture()
        (self.root/'TEST_ONLY.txt').unlink()
        self.assertEqual(self.os.review(self.cid,'douyin')['rights_status'],'rights_pending')
        self.assertEqual(self.os.review(self.cid,'douyin')['license_evidence_status'],'not_verified')

    def test_approval_required_then_ready(self):
        self.clear_fixture()
        self.assertEqual(self.os.review(self.cid,'douyin')['status'],'rights_pending')
        self.assertEqual(self.os.approve(self.cid,'douyin','EDITOR')['status'],'rights_pending')
        with self.assertRaises(ValueError):
            self.os.approve_publish_rights('villa-dr','douyin','OWNER','evidence.pdf','approved rights',False)
        self.assertEqual(self.os.approve_publish_rights('villa-dr','douyin','OWNER','evidence.pdf','approved rights',True),'publish_cleared')
        self.assertEqual(self.os.review(self.cid,'douyin')['status'],'ready_to_publish')
        self.assertEqual(self.os.review(self.cid,'xiaohongshu')['status'],'blocked')

    def test_rights_clearance_is_invalidated_by_asset_change(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','EDITOR')
        self.os.approve_publish_rights('villa-dr','douyin','OWNER','evidence.pdf','approved rights',True)
        asset=next(a for a in self.os.rows('assets') if a['project_id']=='villa-dr')
        with self.os.db:
            d=asset['data']|{'source_url':'https://changed.example/image.jpg'}
            self.os.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(d),asset['id']))
        self.assertEqual(self.os.review(self.cid,'douyin')['rights_status'],'rights_pending')

    def test_rights_pending_cannot_enter_manual_publish(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','EDITOR')
        self.assertEqual(self.os.review(self.cid,'douyin')['status'],'rights_pending')
        with self.assertRaises(ValueError):self.os.begin_manual(self.cid,'douyin')

    def test_revision_immutable_and_approval_invalidated(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','TEST')
        with self.assertRaises(Exception):
            self.os.db.execute('UPDATE revisions SET data=?',('{}',))
        self.os.db.rollback()
        d=copy.deepcopy(self.os.latest(self.cid,'douyin')['data']);d['body']+='\n面积999平方米，造价1亿元。'
        self.os.add_revision(self.cid,'douyin',d)
        codes={x['code'] for x in self.os.review(self.cid,'douyin')['hard_blocks']}
        self.assertTrue({'semantic_review','approval'}.issubset(codes))

    def test_evidence_change_invalidates_approval(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','TEST')
        (self.root/'TEST_ONLY.txt').write_text('CHANGED TEST DOCUMENT')
        self.assertEqual(self.os.review(self.cid,'douyin')['status'],'rights_pending')
        self.assertIn('approval',{x['code'] for x in self.os.review(self.cid,'douyin')['hard_blocks']})

    def test_revoked_fact_blocks(self):
        self.clear_fixture()
        with self.os.db:
            row=self.os.db.execute('SELECT * FROM facts WHERE id=?',('villa-dr:name',)).fetchone()
            d=json.loads(row['data']);d['verified']=False
            self.os.db.execute('UPDATE facts SET data=? WHERE id=?',(dump(d),row['id']))
        self.assertIn('facts',{x['code'] for x in self.os.review(self.cid,'douyin')['hard_blocks']})

    def test_corrupted_image_blocks_and_export_fails(self):
        (self.root/'media/villa-dr-01.jpg').write_bytes(b'corrupt')
        self.assertIn('integrity',{x['code'] for x in self.os.review(self.cid,'douyin')['hard_blocks']})
        with self.assertRaises(ValueError):self.os.package(self.cid,'douyin')

    def test_fixture_export_keeps_exact_bytes_and_block(self):
        self.clear_fixture()
        asset=next(a['data'] for a in self.os.rows('assets') if a['project_id']=='villa-dr')
        folder=self.os.package(self.cid,'xiaohongshu')
        manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        exported=folder/manifest['files'][0]['file']
        self.assertEqual(exported.read_bytes(),(self.root/asset['path']).read_bytes())
        self.assertEqual(hashlib.sha256(exported.read_bytes()).hexdigest(),asset['sha256'])
        self.assertEqual(manifest['review']['rights_status'],'rights_pending')

    def test_known_duplicate_blocks(self):
        self.clear_fixture()
        with self.os.db:
            self.os.db.execute('INSERT INTO history VALUES(?,?,?)',('test-duplicate','douyin',dump({'project_id':'villa-dr'})))
        self.assertIn('duplicate',{x['code'] for x in self.os.review(self.cid,'douyin')['hard_blocks']})

    def test_seven_day_queue_is_idempotent(self):
        start=date(2026,9,15)
        self.os.plan(start);self.os.plan(start)
        rows=self.os.db.execute('SELECT * FROM queue').fetchall()
        self.assertEqual(len(rows),7)
        self.assertEqual(sum(r['content_id'] is not None for r in rows),2)
        self.assertEqual(self.os.today(start)['ready_contents'],0)
        self.assertEqual(self.os.db.execute('SELECT COUNT(*) FROM revisions').fetchone()[0],4)

    def test_queue_rolls_forward_without_duplicates(self):
        self.os.plan(date(2026,9,15));self.os.plan(date(2026,9,16))
        self.assertEqual(self.os.today(date(2026,9,16))['queue_slots'],7)
        self.assertEqual(self.os.db.execute('SELECT COUNT(DISTINCT content_id) FROM queue').fetchone()[0],2)

    def test_one_job_only_even_second_connection(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','TEST')
        self.os.approve_publish_rights('villa-dr','douyin','OWNER','evidence.pdf','approved rights',True)
        self.os.begin_manual(self.cid,'douyin')
        other=OS(self.root)
        try:
            with self.assertRaises(ValueError):other.begin_manual(self.cid,'douyin')
        finally:other.close()

    def test_unknown_does_not_retry(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','TEST')
        self.os.approve_publish_rights('villa-dr','douyin','OWNER','evidence.pdf','approved rights',True)
        j=self.os.begin_manual(self.cid,'douyin');self.os.job_status(j,'unknown')
        with self.assertRaises(ValueError):self.os.job_status(j,'submitted')
        with self.assertRaises(ValueError):self.os.begin_manual(self.cid,'douyin')

    def test_cannot_mark_published_without_receipt(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','TEST')
        self.os.approve_publish_rights('villa-dr','douyin','OWNER','evidence.pdf','approved rights',True)
        j=self.os.begin_manual(self.cid,'douyin');self.os.job_status(j,'submitted')
        with self.assertRaises(ValueError):self.os.job_status(j,'published')
        self.assertEqual(self.os.db.execute('SELECT state FROM jobs WHERE id=?',(j,)).fetchone()[0],'submitted')

    def test_pause_blocks_job(self):
        self.clear_fixture();self.os.approve(self.cid,'douyin','TEST');self.os.pause(True)
        with self.assertRaises(ValueError):self.os.begin_manual(self.cid,'douyin')
        self.assertEqual(self.os.run()['ready_contents'],0)

    def test_trace_log_is_append_only(self):
        self.os.review(self.cid,'douyin')
        with self.assertRaises(Exception):self.os.db.execute('DELETE FROM events')
        self.os.db.rollback()
        events=self.os.db.execute('SELECT * FROM events ORDER BY id').fetchall()
        self.assertTrue(events)
        for a,b in zip(events,events[1:]):self.assertEqual(a['hash'],b['previous_hash'])

    def test_unsubstantiated_registry_permissions_rejected(self):
        file=self.root/'invalid.json'
        file.write_text(json.dumps({'accounts':[{'platform':'xiaohongshu','data':{'history_verified':True}}]}))
        with self.assertRaises(ValueError):self.os.import_registry(file,'TEST')
        self.assertFalse(self.os.account('xiaohongshu')['history_verified'])

    def test_two_platform_versions_are_distinct(self):
        self.assertNotEqual(self.os.latest(self.cid,'douyin')['data']['body'],self.os.latest(self.cid,'xiaohongshu')['data']['body'])

    def test_daily_refresh_preserves_manual_revision(self):
        d=copy.deepcopy(self.os.latest(self.cid,'douyin')['data']);d['body']='人工正在修改，不能覆盖'
        self.os.add_revision(self.cid,'douyin',d)
        self.os.plan(date(2026,9,15))
        self.assertEqual(self.os.latest(self.cid,'douyin')['data']['body'],d['body'])


class RuntimeAssetIntegrityTest(unittest.TestCase):
    def test_restored_seed_media_paths_and_sha256(self):
        seed=json.loads((ROOT/'seed.json').read_text(encoding='utf-8'))
        assets=seed.get('assets',[])
        self.assertTrue(assets,'runtime seed contains no assets')
        media_root=(ROOT/'media').resolve()
        for asset in assets:
            data=asset.get('data',{})
            with self.subTest(asset_id=asset.get('id')):
                path=(ROOT/data['path']).resolve()
                self.assertTrue(path.is_relative_to(media_root),'asset path escapes media directory')
                self.assertTrue(path.is_file(),'asset file missing: '+data['path'])
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),data.get('sha256'))


if __name__=='__main__':unittest.main(verbosity=2)
