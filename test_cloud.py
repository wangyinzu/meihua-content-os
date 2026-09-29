import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from fixtures import init_mock
from pipeline import Runtime
from content_os import dump
from ai_decision import scheduled
from cloud_checkpoint import pack,unpack,initialize,fetch
from cloud_once import cycle


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'production'
        self.app=init_mock(self.root,count=1)
        # Test-only host fixture. Mock-origin assets stay blocked in production.
        with self.app.db:self.app.db.execute('UPDATE settings SET value=? WHERE key="environment"',(dump('production'),))
        self.app.environment='production';self.app.config.update(autonomy='human_approval',ai_enabled=True,publishing_disabled=True)
        self.app.config_path.write_text(json.dumps(self.app.config),encoding='utf-8')
        self.env=patch.dict(os.environ,{},clear=True);self.env.start()
        self.now=datetime.now(timezone.utc)
    def tearDown(self):self.env.stop();self.app.close();self.tmp.cleanup()
    def test_keyless_production_isolated_mock_chain(self):
        scheduled(self.app,self.now)
        report=json.loads((self.root/'ai_runtime_status.json').read_text(encoding='utf-8'))
        self.assertEqual(report['ai_mode'],'mock_test')
        self.assertFalse(report['real_publication_allowed'])
        self.assertEqual(report['queue_days'],14)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0],0)
        child=Runtime(self.root/'ai_test')
        try:
            self.assertEqual(child.environment,'mock')
            self.assertEqual(child.db.execute('SELECT COUNT(*) FROM ai_decisions').fetchone()[0],3)
        finally:child.close()
    def test_partial_live_config_does_not_silently_use_mock(self):
        with patch.dict(os.environ,{'AI_PROVIDER':'openai'}):
            results=scheduled(self.app,self.now)
        self.assertTrue(all(x['state']=='blocked' for x in results))
        self.assertFalse((self.root/'ai_test').exists())
    def test_checkpoint_roundtrip_and_no_backups(self):
        scheduled(self.app,self.now)
        target=Path(self.tmp.name)/'state.zip';pack(self.root,target)
        restored=Path(self.tmp.name)/'restored';unpack(target,restored)
        self.assertTrue((restored/'ai_test/content.sqlite').exists())
        self.assertFalse((restored/'ai_test/backups').exists())
        self.assertFalse((restored/'ai_test/packages').exists())
        with self.assertRaises(ValueError):unpack(target,restored)
    def test_checkpoint_excludes_long_term_asset_bytes(self):
        asset=self.app.rows('assets')[0];data=asset['data'];data['durable_store']='private_github_release_v1';data['durable_asset_name']=data['sha256']+Path(data['path']).suffix
        with self.app.db:self.app.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(data),asset['id']))
        target=Path(self.tmp.name)/'durable.zip';pack(self.root,target)
        with zipfile.ZipFile(target) as z:self.assertNotIn(data['path'],z.namelist())

    def test_qualified_assets_are_marked_and_restored_from_durable_store(self):
        from durable_assets import sync_qualified,restore_missing,STORE
        project=next(p for p in self.app.rows('projects') if p['id']=='mock-01');project['data']['public_collection']=True
        with self.app.db:self.app.db.execute('UPDATE projects SET data=? WHERE id=?',(dump(project['data']),project['id']))
        class Store:
            def __init__(self):self.data={};self.i=0
            def put(self,path,name):self.data[name]=Path(path).read_bytes();self.i+=1;return {'name':name,'asset_id':self.i,'size':len(self.data[name])}
            def get(self,name,target):Path(target).parent.mkdir(parents=True,exist_ok=True);Path(target).write_bytes(self.data[name])
        store=Store();result=sync_qualified(self.app,store,{project['id']})
        self.assertEqual(result['qualified_projects'],1)
        row=next(a for a in self.app.rows('assets') if a['project_id']==project['id']);self.assertEqual(row['data']['durable_store'],STORE)
        path=self.app.root/row['data']['path'];path.unlink();self.assertEqual(restore_missing(self.app,store),1);self.assertTrue(path.exists())

    def test_release_asset_listing_reads_all_pages(self):
        from durable_assets import GitHubReleaseStore
        store=GitHubReleaseStore('owner/repo')
        first=[{'name':f'asset-{i}','size':i} for i in range(100)]
        second=[{'name':f'asset-{i}','size':i} for i in range(100,117)]
        with patch.object(store,'release',return_value={'id':1}),patch.object(
            store,'_run',side_effect=[json.dumps(first),json.dumps(second)]) as run:
            assets=store.assets()
        self.assertEqual(len(assets),117)
        self.assertEqual(assets['asset-116']['size'],116)
        self.assertIn('page=2',run.call_args_list[1].args[0][-1])
    def test_cloud_projection_includes_only_strict_public_inventory(self):
        from cloud_cockpit_snapshot import public_inventory
        assets=[{'id':f'a{i}','project_id':'qualified','data':dump({'durable_store':'private_github_release_v1','pixels':[2000,1400]})} for i in range(9)]
        assets+= [{'id':f'b{i}','project_id':'short','data':dump({'durable_store':'private_github_release_v1'})} for i in range(8)]
        raw={'state':{'public_mock':{'tables':[{'name':'projects','rows':[{'id':'qualified','data':dump({'name':'Qualified','source':'https://example.com/q'})},{'id':'short','data':dump({'name':'Short','source':'https://example.com/s'})}]},{'name':'assets','rows':assets},{'name':'facts','rows':[{'project_id':'qualified','data':dump({'verified':True,'source':'https://example.com/q','value':'Qualified'})}] }]}}}
        result=public_inventory(raw);self.assertEqual([p['id'] for p in result],['qualified']);self.assertEqual(len(result[0]['assets']),9)
        self.assertEqual(result[0]['inventory_class'],'production_candidate_inventory')
        self.assertEqual(result[0]['rights_status'],'rights_pending');self.assertFalse(result[0]['publishable'])
    def test_cloud_projection_merges_durable_images_into_live_projects(self):
        from cloud_cockpit_snapshot import merge_inventory
        live=[{'id':'same','name':'Live','assets':[{'id':'a1','available':False,'visual':{'description':'kept'}}]}]
        durable=[{'id':'same','name':'Stored','assets':[{'id':'a1','available':True,'durable_asset_id':41,'pixels':[2400,1600]},{'id':'a2','available':True,'durable_asset_id':42,'pixels':[1600,2400]}]}]
        merged=merge_inventory(live,durable)
        self.assertEqual(len(merged),1);self.assertEqual(len(merged[0]['assets']),2)
        self.assertEqual(merged[0]['assets'][0]['durable_asset_id'],41)
        self.assertEqual(merged[0]['assets'][0]['visual']['description'],'kept')
    def test_content_library_uses_final_revisions_and_matching_independent_review(self):
        from cloud_cockpit_snapshot import content_library
        def slot(cid):return {'plan_id':'week-2026-09-28','content_id':cid,'day':'2026-09-28','role':'primary','status':'production_complete','project_id':'p1'}
        ids=['a1','a2','a3','a4','a5','a6','a7','a8','a9']
        def revision(cid,body):return {'content_id':cid,'platform':'douyin','version':1,'created_at':'2026-09-27T10:00:00Z','data':json.dumps({'title':'Final','body':body,'hashtags':['#space'],'asset_ids':ids,'cover_asset':'a1','source_url':'https://example.test'})}
        draft={'title':'Final','body':'Reviewed body','hashtags':['#space'],'asset_ids':ids,'cover_asset':'a1','source_url':'https://example.test'}
        decision={'environment':'production','at':'2026-09-27T10:01:00Z','input_refs':json.dumps({'project_evidence':{'p1':'hash'}}),'result':json.dumps({'independent_review':{'approved':True,'reviewed_asset_ids':ids,'issues':[]},'platforms':{'douyin':draft}})}
        raw={'state':{'live_ai':{'tables':[{'name':'weekly_slots','rows':[slot('c1'),slot('c2')]},{'name':'revisions','rows':[revision('c1','Reviewed body'),revision('c2','Changed body')]},{'name':'ai_decisions','rows':[decision]}]}}}
        result=content_library(raw,[{'id':'p1','name':'Project One'}])
        self.assertEqual([x['reviews']['douyin']['status'] for x in result],['passed','missing'])
        self.assertEqual(result[0]['drafts']['douyin']['body'],'Reviewed body')
        self.assertNotIn('source_url',result[0]['drafts']['douyin'])

    def test_weekly_projection_timestamps_each_slot_update(self):
        from control_center import projection
        from weekly_automation import schema
        schema(self.app)
        project=self.app.rows('projects')[0]['id'];at='2026-09-28T08:20:00Z'
        with self.app.db:
            self.app.db.execute("INSERT INTO weekly_plans(id,week_start,timezone,state,expected,started_at,updated_at) VALUES('week-test','2026-09-28','Asia/Shanghai','producing',14,?,?)",(at,at))
            self.app.db.execute("INSERT INTO weekly_slots(plan_id,day,role,project_id,status,ordinal) VALUES('week-test','2026-09-28','primary',?,'production_complete',0)",(project,))
            self.app.db.execute("INSERT INTO weekly_slots(plan_id,day,role,project_id,status,ordinal) VALUES('week-test','2026-09-28','backup',?,'pending',1)",(project+'-backup',))
            self.app.event('weekly_slot_updated',{'plan_id':'week-test','day':'2026-09-28','role':'primary','status':'production_complete'})
        view,_=projection(self.root,'local')
        updates={slot['role']:slot['updated_at'] for slot in view['weekly_plan']['slots']}
        self.assertTrue(updates['primary'])
        self.assertIsNone(updates['backup'])
    def test_checkpoint_rejects_tampered_file(self):
        path=Path(self.tmp.name)/'bad.zip'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('data','tampered');z.writestr('checkpoint-manifest.json',json.dumps({'data':'wrong'}))
        with self.assertRaises(ValueError):unpack(path,Path(self.tmp.name)/'out')
    def test_cloud_cycle_preserves_publication_prohibition(self):
        result=cycle(self.root)
        self.assertTrue(result['real_publication_disabled'])
        self.assertEqual(result['ai_runtime']['ai_mode'],'mock_test')
    def test_paused_host_does_not_run_ai(self):
        self.app.pause(True);cycle(self.root)
        self.assertFalse((self.root/'ai_test').exists())
    def test_bootstrap_cannot_reset_existing_cloud_state(self):
        class Result:
            returncode=0
            stdout='{"total_count":1}'
        with patch.dict(os.environ,{'GITHUB_REPOSITORY':'owner/repo'}),patch('subprocess.run',return_value=Result()):
            with self.assertRaises(ValueError):initialize('unused','unused')
    def test_production_publish_disabled_before_network_access(self):
        with patch.object(self.app,'adapter',side_effect=AssertionError('network adapter should not be reached')):
            self.app.publish_due(self.now)
    def test_checkpoint_rejects_path_escape(self):
        import hashlib
        path=Path(self.tmp.name)/'escape.zip'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('../escaped','x')
            z.writestr('checkpoint-manifest.json',json.dumps({'../escaped':hashlib.sha256(b'x').hexdigest()}))
        with self.assertRaises(ValueError):unpack(path,Path(self.tmp.name)/'out')
        self.assertFalse((Path(self.tmp.name)/'escaped').exists())
    def test_failed_seed_closes_database(self):
        target=Path(self.tmp.name)/'broken'
        with patch.object(Runtime,'seed',side_effect=ValueError('test failure')):
            with self.assertRaises(ValueError):init_mock(target,count=1)
        database=target/'content.sqlite'
        renamed=target/'closed.sqlite'
        database.rename(renamed)
        self.assertTrue(renamed.exists())

    def test_fetch_uses_creation_time_not_artifact_id(self):
        from types import SimpleNamespace
        inventory={'artifacts':[
            {'id':200,'created_at':'2026-09-16T06:37:00Z','expired':False,'workflow_run':{'id':1}},
            {'id':100,'created_at':'2026-09-16T06:42:00Z','expired':False,'workflow_run':{'id':2}}]}
        with patch.dict(os.environ,{'GITHUB_REPOSITORY':'owner/repo'}),patch('cloud_checkpoint.subprocess.run',side_effect=[SimpleNamespace(returncode=0,stdout=json.dumps(inventory)),SimpleNamespace(returncode=0)]) as calls,patch('cloud_checkpoint.unpack'):
            fetch('unused')
            self.assertEqual(calls.call_args_list[1].args[0][3],'2')


if __name__=='__main__':unittest.main()
