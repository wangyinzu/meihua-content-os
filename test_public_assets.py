import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from fixtures import init_mock
from public_assets import DEFAULT,Page,collect,discover,ingest,public_url,source_adapter
from content_os import dump
from ai_decision import context,run
from architecture_source_registry import SOURCES,active_source_urls


class PublicAssetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.app=init_mock(Path(self.tmp.name)/'mock',count=0)
        self.app.config['public_source_test_mode']=True
    def tearDown(self):self.app.close();self.tmp.cleanup()
    def test_public_research_continues_without_fake_license(self):
        cid=self.app.generate('villa-dr')
        r=self.app.review(cid,'douyin',False)
        self.assertNotIn('rights',{x['code'] for x in r['hard_blocks']})
        self.assertEqual(r['rights_result'],'public_research_test_not_a_license')
        self.assertFalse(any(x['data']['status']=='authorized' for x in self.app.rows('licenses')))
        self.assertNotIn('villa-dr',[x['id'] for x in context(self.app)['eligible_projects']])
        self.assertIn('image_count',{x['code'] for x in r['hard_blocks']})
    def test_mock_flag_cannot_unlock_production(self):
        cid=self.app.generate('villa-dr');self.app.environment='production'
        self.assertEqual(self.app.review(cid,'douyin',False)['rights_status'],'rights_pending')
    def test_company_claim_stays_blocked_even_if_template_matches(self):
        cid=self.app.generate('villa-dr');d=self.app.latest(cid,'douyin')['data']
        d['body']='美华建设承建本项目。'
        self.app.add_revision(cid,'douyin',d)
        p=next(x['data'] for x in self.app.rows('projects') if x['id']=='villa-dr')
        p['template']['douyin']=d
        with self.app.db:self.app.db.execute('UPDATE projects SET data=? WHERE id=?',(dump(p),'villa-dr'))
        self.assertIn('facts',{b['code'] for b in self.app.review(cid,'douyin',False)['hard_blocks']})
    def test_private_asset_never_bypassed(self):
        cid=self.app.generate('villa-dr');aid=self.app.latest(cid,'douyin')['data']['asset_ids'][0]
        a=next(x['data'] for x in self.app.rows('assets') if x['id']==aid);a['public_status']='private'
        with self.app.db:self.app.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(a),aid))
        self.assertIn('privacy',{b['code'] for b in self.app.review(cid,'douyin',False)['hard_blocks']})
    def test_internal_targets_rejected(self):
        for url in ['file:///etc/passwd','http://example.com','https://user:pass@example.com']:
            with self.assertRaises(ValueError):public_url(url)
        with patch('socket.getaddrinfo',return_value=[(None,None,None,None,('127.0.0.1',443))]):
            with self.assertRaises(ValueError):public_url('https://example.com')
        with patch('socket.getaddrinfo',return_value=[(None,None,None,None,('8.8.8.8',443))]):
            self.assertEqual(public_url('https://example.com/©photo.jpg'),'https://example.com/%C2%A9photo.jpg')
    def test_discovery_download_original_bytes_and_dedupe(self):
        stream=io.BytesIO();Image.new('RGB',(2000,1400),'tan').save(stream,format='JPEG');original=stream.getvalue()
        class Client:
            bytes=0
            def get(self,url,limit=0):
                if url.endswith('photo.jpg'):return url,'image/jpeg',original
                return url,'text/html',b'<h1>Example villa</h1><a href="/projects/example">Project</a><picture><source srcset="photo.jpg 2000w"><img src="photo.jpg"></picture>'
        client=Client();url='https://example.com/projects/example'
        self.assertEqual(discover(client,'https://example.com/',2),[url])
        result=ingest(self.app,client,url,DEFAULT)
        self.assertEqual(result['images'],1)
        asset=next(x for x in self.app.rows('assets') if x['project_id']==result['project_id'])
        self.assertEqual((self.app.root/asset['data']['path']).read_bytes(),original)
        self.assertEqual(ingest(self.app,client,url,DEFAULT)['status'],'duplicate_project')
        cid=self.app.generate(result['project_id'])
        self.assertIsNone(cid)  # Flat single image cannot enter content production.
        self.assertNotIn(result['project_id'],[p['id'] for p in context(self.app)['eligible_projects']])
    def test_discovery_follows_project_index_pagination(self):
        class Client:
            def get(self,url,limit=0):
                if url.endswith('/page/2'):
                    return url,'text/html',b'<a href="/projects/second-house">Second</a>'
                return url,'text/html',b'<a href="/projects/first-house">First</a><a rel="next" href="/projects/page/2">Next</a>'
        self.assertEqual(discover(Client(),'https://example.com/projects',10),[
            'https://example.com/projects/first-house','https://example.com/projects/second-house'])
    def test_discovery_respects_page_limit_and_preserves_unvisited_pages(self):
        class Client:
            def get(self,url,limit=0):
                page=int(url.rsplit('/',1)[-1]) if '/page/' in url else 1
                link=f'<a href="/projects/page/{page+1}" rel="next">Next</a>' if page<5 else '<a href="/projects/fifth-house">Fifth</a>'
                return url,'text/html',link.encode()
        pages=[];visited=[]
        self.assertEqual(discover(Client(),'https://example.com/projects',10,2,pages,visited),[])
        self.assertEqual(len(visited),2);self.assertTrue(pages)
        found=discover(Client(),'https://example.com/projects',10,5,pages,visited)
        self.assertEqual(found,['https://example.com/projects/fifth-house'])
        self.assertEqual(len(visited),5);self.assertFalse(pages)
    def test_site_adapters_recognize_project_routes(self):
        class Client:
            def get(self,url,limit=0):
                if 'e-architect' in url:
                    return url,'text/html',b'<a href="/london/sample-building">Project</a><a href="/architecture-news">News</a>'
                if 'archinect' in url:
                    return url,'text/html',b'<a href="/firms/project/123/sample-building/456">Project</a><a href="/people/cover/123/name">Person</a>'
                if 'worldarchitecture' in url:
                    return url,'text/html',b'<a href="/architecture-projects/abc/sample-project-pages.html">Project</a><a href="/architecture-projects/">Index</a>'
                return url,'text/html',b'<a href="/en/news/sample-building">Project</a><a href="/en">Index</a>'
        self.assertEqual(source_adapter('https://www.e-architect.com/projects').discover(Client(),'https://www.e-architect.com/projects',5),
                         ['https://www.e-architect.com/london/sample-building'])
        self.assertEqual(source_adapter('https://www.metalocus.es/en').discover(Client(),'https://www.metalocus.es/en',5),
                         ['https://www.metalocus.es/en/news/sample-building'])
        self.assertEqual(source_adapter('https://archinect.com/home/projects').discover(Client(),'https://archinect.com/home/projects',5),
                         ['https://archinect.com/firms/project/123/sample-building/456'])
        self.assertEqual(source_adapter('https://worldarchitecture.org/').discover(Client(),'https://worldarchitecture.org/',5),
                         ['https://worldarchitecture.org/architecture-projects/abc/sample-project-pages.html'])
    def test_registry_activates_only_measured_high_density_sources(self):
        self.assertGreaterEqual(len(SOURCES),10)
        self.assertEqual(active_source_urls(),[
            'https://www.gensler.com/projects','https://studiosaxe.com/projects/',
            'https://www.lakeflato.com/projects','https://www.som.com/projects/',
            'https://www.shl.dk/work/','https://batesmasi.com/projects/',
        ])

    def test_registry_activates_measured_gensler_source(self):
        from architecture_source_registry import SOURCES
        new_ids={'shl','bates-masi','studio-saxe','lake-flato','som'}
        studios=[s for s in SOURCES if s['kind']=='studio']
        self.assertGreaterEqual(len(studios),27)
        active={s['id'] for s in studios if s['status']=='active'}
        self.assertTrue(new_ids <= active)
        self.assertIn('gensler',active)
        self.assertNotIn('sasaki',active)
        gensler=next(s for s in studios if s['id']=='gensler')
        self.assertGreaterEqual(gensler['nine_image_rate'],0.5)
        self.assertGreaterEqual(gensler['average_effective_images'],9)
        for source in (s for s in studios if s['id'] in new_ids):
            self.assertGreaterEqual(source['samples'],1)
            self.assertGreaterEqual(source['nine_image_rate'],0.5)

    def test_supply_download_budget_remains_bounded(self):
        from public_assets import PublicClient
        client=PublicClient()
        self.assertEqual(client.budget,96*1024**2)
        self.assertEqual(client.MAX_REQUESTS,1800)

    def test_collection_respects_bounded_refill_inventory_cap_above_default(self):
        from public_assets import collect
        self.app.config['public_collection']={'enabled':True,'sources':[],'max_inventory_projects':120}
        with self.app.db:
            for i in range(30):
                self.app.db.execute('INSERT INTO projects VALUES(?,?)',
                                    (f'public-{i}',json.dumps({'name':f'Project {i}','public_collection':True})))
        report=collect(self.app)
        self.assertEqual(report['status'],'completed')
        self.assertEqual(len([p for p in self.app.rows('projects') if p['data'].get('public_collection')]),30)

    def test_incomplete_import_is_removed_after_nine_image_gate(self):
        from public_assets import _discard_incomplete_project
        project_id='incomplete-public-project'
        path=self.app.root/'media'/'incomplete.jpg';path.write_bytes(b'not-retained')
        with self.app.db:
            self.app.db.execute('INSERT INTO projects VALUES(?,?)',(project_id,json.dumps({'source':'https://www.shl.dk/work/sample','public_collection':True})))
            self.app.db.execute('INSERT INTO assets VALUES(?,?,?)',('incomplete-asset',project_id,json.dumps({'path':'media/incomplete.jpg'})))
            self.app.db.execute('INSERT INTO facts VALUES(?,?,?)',('incomplete-fact',project_id,'{}'))
        _discard_incomplete_project(self.app,project_id)
        self.assertFalse(path.exists())
        self.assertFalse(any(p['id']==project_id for p in self.app.rows('projects')))
        self.assertFalse(any(a['project_id']==project_id for a in self.app.rows('assets')))

    def test_missing_media_recovery_preserves_referenced_project(self):
        from public_assets import _discard_project_assets
        project_id='referenced-public-project'
        with self.app.db:
            self.app.db.execute('INSERT INTO projects VALUES(?,?)',(project_id,json.dumps({'source':'https://www.som.com/projects/sample','public_collection':True})))
            self.app.db.execute('INSERT INTO assets VALUES(?,?,?)',('missing-asset',project_id,json.dumps({'path':'media/missing.jpg'})))
            self.app.db.execute('INSERT INTO contents VALUES(?,?,?)',('referencing-content',project_id,'topic'))
        _discard_project_assets(self.app,project_id)
        self.assertTrue(any(p['id']==project_id for p in self.app.rows('projects')))
        self.assertFalse(any(a['project_id']==project_id for a in self.app.rows('assets')))
        self.assertTrue(all(s['nine_image_rate']>0 for s in SOURCES if s['status']=='active'))
    def test_long_term_asset_does_not_depend_on_short_cache(self):
        from public_assets import _requeue_missing_active_media
        project_id='durable-public-project';source='https://www.som.com/projects/durable'
        with self.app.db:
            self.app.db.execute('INSERT INTO projects VALUES(?,?)',(project_id,json.dumps({'source':source,'public_collection':True})))
            self.app.db.execute('INSERT INTO assets VALUES(?,?,?)',('durable-asset',project_id,json.dumps({'path':'media/not-cached.jpg','durable_store':'private_github_release_v1'})))
        processed={source};_requeue_missing_active_media(self.app,processed,{'www.som.com'})
        self.assertIn(source,processed);self.assertTrue(any(a['project_id']==project_id for a in self.app.rows('assets')))

    def test_missing_cache_asset_does_not_delete_durable_candidate_images(self):
        from public_assets import _requeue_missing_active_media
        project_id='mixed-durable-public-project';source='https://www.som.com/projects/mixed'
        with self.app.db:
            self.app.db.execute('INSERT INTO projects VALUES(?,?)',(project_id,json.dumps({'source':source,'public_collection':True})))
            for i in range(9):
                self.app.db.execute('INSERT INTO assets VALUES(?,?,?)',(f'durable-{i}',project_id,json.dumps({
                    'path':f'media/missing-{i}.jpg','durable_store':'private_github_release_v1'})))
            self.app.db.execute('INSERT INTO assets VALUES(?,?,?)',('cache-only',project_id,json.dumps({'path':'media/evicted.jpg'})))
        processed={source};_requeue_missing_active_media(self.app,processed,{'www.som.com'})
        rows=[a for a in self.app.rows('assets') if a['project_id']==project_id]
        self.assertEqual(len(rows),9)
        self.assertTrue(all(a['data']['durable_store']=='private_github_release_v1' for a in rows))
        self.assertNotIn(source,processed)
    def test_sasaki_adapter_excludes_language_duplicates(self):
        class Client:
            def get(self,url,limit=0):
                return url,'text/html',b'<a href="/projects/sample">EN</a><a href="/zh/projects/sample">ZH</a>'
        self.assertEqual(source_adapter('https://www.sasaki.com/projects/').discover(Client(),'https://www.sasaki.com/projects/',5),
                         ['https://www.sasaki.com/projects/sample'])
    def test_collection_discovers_all_sources_before_round_robin_ingest(self):
        self.app.config['public_collection']={'enabled':True,'sources':['https://one.example/projects','https://two.example/projects'],
            'pages_per_source':1,'projects_per_run':1,'images_per_project':16}
        class Client:
            bytes=0
            def get(self,url,limit=0):
                if url.endswith('/projects'):
                    host=url.split('/')[2]
                    return url,'text/html',('<a href="/projects/a">A</a><a href="/projects/b">B</a>').encode()
                return url,'text/html',b'<h1>Too few</h1>'
        report=collect(self.app,Client())
        self.assertEqual(report['discovered_projects'],4)
        self.assertEqual(report['source_stats']['one.example']['attempted'],2)
        self.assertEqual(report['source_stats']['two.example']['attempted'],2)
        checkpoint=json.loads((self.app.root/'public_collection_checkpoint.json').read_text())
        self.assertEqual(len(checkpoint['processed']),4)
        self.assertFalse(checkpoint['pending'])
    def test_collection_resumes_unvisited_source_pages(self):
        self.app.config['public_collection']={'enabled':True,'sources':['https://one.example/projects'],
            'pages_per_source':1,'projects_per_run':4,'images_per_project':16}
        class Client:
            bytes=0
            def __init__(self):self.calls=[]
            def get(self,url,limit=0):
                self.calls.append(url)
                if url.endswith('/projects'):
                    body='<a href="/projects/first-house">First</a><a rel="next" href="/projects/page/2">Next</a>'
                elif url.endswith('/page/2'):
                    body='<a href="/projects/second-house">Second</a>'
                else:body='<h1>House</h1>'
                return url,'text/html',body.encode()
        client=Client()
        first=collect(self.app,client)
        second=collect(self.app,client)
        self.assertEqual(first['source_pages_pending'],1)
        self.assertIn('https://one.example/projects/page/2',client.calls)
        self.assertEqual(second['source_pages_pending'],0)
        self.assertEqual(second['discovered_projects'],1)
    def test_collection_records_specific_reasons_for_skipped_sources_and_projects(self):
        self.app.config['public_collection']={'enabled':True,'sources':['https://one.example/projects','https://two.example/projects'],
            'pages_per_source':1,'projects_per_run':4,'images_per_project':16}
        class Client:
            bytes=0
            def get(self,url,limit=0):
                if url=='https://one.example/projects':raise ValueError('robots_disallow')
                if url=='https://two.example/projects':return url,'text/html',b'<a href="/projects/blocked-house">Blocked</a>'
                raise ValueError('cross_origin_redirect_requires_direct_source')
        report=collect(self.app,Client())
        self.assertEqual([(r['stage'],r['status'],r['reason']) for r in report['results']],
                         [('index_discovery','skipped','robots_disallow'),
                          ('project_ingest','skipped','cross_origin_redirect_requires_direct_source')])
    def test_budget_exhaustion_advances_cursor_after_preserving_candidate(self):
        self.app.config['public_collection']={'enabled':True,'sources':['https://one.example/projects','https://two.example/projects'],
            'pages_per_source':1,'projects_per_run':1,'images_per_project':16}
        (self.app.root/'public_collection_checkpoint.json').write_text(json.dumps({
            'processed':[],'pending':{'one.example':['https://one.example/projects/a'],
            'two.example':['https://two.example/projects/b']},'batches':1,'source_cursor':'two.example'}))
        calls=[]
        class Client:
            bytes=0
            def get(_,url,limit=0):
                calls.append(url)
                if url.endswith('/projects'):return url,'text/html',b''
                raise ValueError('download_budget_exhausted')
        collect(self.app,Client())
        attempted=[url for url in calls if '/projects/' in url]
        self.assertEqual(attempted[0],'https://two.example/projects/b')
        checkpoint=json.loads((self.app.root/'public_collection_checkpoint.json').read_text())
        self.assertEqual(checkpoint['source_cursor'],'one.example')

    def test_pending_candidates_skip_repeated_index_discovery(self):
        self.app.config['public_collection']={'enabled':True,'sources':['https://one.example/projects'],
            'pages_per_source':1,'projects_per_run':1,'images_per_project':16}
        (self.app.root/'public_collection_checkpoint.json').write_text(json.dumps({
            'processed':[],'pending':{'one.example':['https://one.example/projects/a','https://one.example/projects/b']},'batches':1}))
        calls=[]
        class Client:
            bytes=0
            def get(_,url,limit=0):
                calls.append(url);return url,'text/html',b'<h1>Too few</h1>'
        report=collect(self.app,Client())
        self.assertEqual(report['source_stats']['one.example']['attempted'],2)
        self.assertEqual(report['discovered_projects'],0)
        self.assertNotIn('https://one.example/projects',calls)
    def test_repeated_cdn_policy_failure_is_circuit_broken(self):
        calls=[]
        class Client:
            bytes=0
            def get(_,url,limit=0):
                calls.append(url)
                if '/project' in url:
                    images=''.join(f'<img src="https://cdn.example/{n}.jpg">' for n in range(10))
                    return url,'text/html',('<h1>Example</h1>'+images).encode()
                raise ValueError('robots_unavailable')
        result=ingest(self.app,Client(),'https://example.com/project',DEFAULT|{'replenish':True})
        self.assertEqual(result['status'],'no_new_hd_images')
        self.assertEqual(len([url for url in calls if 'cdn.example' in url]),2)
    def test_mock_ai_runs_without_key(self):
        result=run(self.app)
        self.assertEqual(result['state'],'completed')
        row=self.app.db.execute('SELECT result FROM ai_decisions WHERE task="daily"').fetchone()
        result=json.loads(row[0]);self.assertIsNone(result['selected_project'])
        self.assertFalse(result['platforms'])


if __name__=='__main__':unittest.main()
