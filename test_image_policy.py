import copy,json,hashlib,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from fixtures import init_mock
from image_policy import assess,near,analyze,migrate,MIN_IMAGES
from content_os import dump
from public_assets import collect

class NineImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.app=init_mock(Path(self.tmp.name)/'mock',count=2)
        self.cid=self.app.generate('mock-01')
    def tearDown(self):self.app.close();self.tmp.cleanup()
    def codes(self):return {b['code'] for b in self.app.review(self.cid,'douyin',False)['hard_blocks']}
    def test_nine_effective_images_reach_review(self):
        r=self.app.review(self.cid,'douyin',False)
        self.assertEqual(r['image_check']['effective_count'],9)
        self.assertEqual(r['status'],'needs_approval')
    def test_eight_images_fail_even_with_prior_approval(self):
        self.app.approve(self.cid,'douyin','MOCK_TEST')
        d=self.app.latest(self.cid,'douyin')['data'];d['asset_ids']=d['asset_ids'][:8]
        self.app.add_revision(self.cid,'douyin',d|{'platform_visual_override':True})
        self.assertIn('image_count',self.codes())
        self.assertNotEqual(self.app.review(self.cid,'douyin',False)['status'],'needs_approval')
    def test_different_ids_same_original_do_not_count(self):
        rows=[a for a in self.app.rows('assets') if a['project_id']=='mock-01']
        rows[-1]['data']=copy.deepcopy(rows[0]['data'])
        result=assess(self.app,rows,'mock-01')
        self.assertEqual(result['effective_count'],8)
        self.assertEqual(result['rejected'][0]['reason'],'duplicate_bytes')
    def test_resized_or_crop_variant_detected(self):
        row=next(a for a in self.app.rows('assets') if a['project_id']=='mock-01');p=self.app.root/row['data']['path']
        original=analyze(str(p.resolve()),row['data']['sha256'])
        for kind in ('resize','crop'):
            with Image.open(p) as im:
                im=im.resize((1800,1125)) if kind=='resize' else im.crop((0,0,1200,750))
                dest=self.app.root/'media'/(kind+'.png');im.save(dest)
            self.assertTrue(near(original,analyze(str(dest.resolve()),hashlib.sha256(dest.read_bytes()).hexdigest())))
    def test_low_quality_wrong_project_and_missing_fail(self):
        rows=[a for a in self.app.rows('assets') if a['project_id']=='mock-01']
        path=self.app.root/rows[0]['data']['path'];Image.new('RGB',(1600,1000),'white').save(path)
        rows[0]['data']['sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
        rows[1]['project_id']='other';rows[2]['data']['path']='media/missing.png'
        self.assertEqual({x['reason'] for x in assess(self.app,rows,'mock-01')['rejected']},{'low_quality','wrong_project','missing_image'})
    def test_planner_skips_insufficient_candidate(self):
        d=self.app.latest(self.cid,'douyin')['data'];d['asset_ids']=d['asset_ids'][:8];d['image_order']=d['asset_ids'];self.app.add_revision(self.cid,'douyin',d|{'platform_visual_override':True})
        self.app.plan();ids={r[0] for r in self.app.db.execute('SELECT content_id FROM queue')}
        self.assertNotIn(self.cid,ids);self.assertIn('MH-MOCK-02',ids)
    def test_platforms_can_choose_independent_order_and_cover(self):
        self.app.generate('mock-01');d=self.app.latest(self.cid,'xiaohongshu')['data']
        d['asset_ids'].reverse();d['image_order']=d['asset_ids'];d['cover_asset']=d['asset_ids'][0];self.app.add_revision(self.cid,'xiaohongshu',d|{'platform_visual_override':True})
        r=self.app.review(self.cid,'xiaohongshu',False)
        self.assertEqual(r['image_check']['effective_count'],9)
        self.assertFalse({'image_count','image_quality'} & {b['code'] for b in r['hard_blocks']})
    def test_collector_continues_after_insufficient_project(self):
        source=self.app
        class Client:
            bytes=0
            def get(self,url,limit=0):
                if url.endswith('.png'):
                    name=url.rsplit('/',1)[-1];return url,'image/png',(source.root/'media'/name).read_bytes()
                n=8 if url.endswith('short') else 9;prefix='mock-01' if n==8 else 'mock-02'
                html='<h1>fixture only</h1>'+''.join('<img src="https://example.invalid/'+prefix+'-'+str(i+1).zfill(2)+'.png">' for i in range(n))
                return url,'text/html',html.encode()
        target=init_mock(Path(self.tmp.name)/'collector',count=0)
        try:
            target.config['public_collection']={'enabled':True,'sources':['https://example.invalid/projects'],'projects_per_run':1}
            with patch('public_assets.discover',return_value=['https://example.invalid/projects/short','https://example.invalid/projects/enough']):r=collect(target,Client(),True)
            self.assertEqual([x['candidate_state'] for x in r['results']],['rejected_insufficient_images','pending_semantic_review'])
            self.assertEqual(r['results'][1]['image_check']['effective_count'],9)
        finally:target.close()

class BoundedVisualTests(unittest.TestCase):
    def test_hydrate_restores_exact_bytes_without_changing_metadata(self):
        from cloud_v1 import hydrate
        import tempfile
        from pathlib import Path
        raw=b'original-bytes'
        with tempfile.TemporaryDirectory() as td:
            row={'id':'asset','data':{'path':'media/a.jpg','origin':'public_web','source_page':'https://example.invalid/project','source_url':'https://example.invalid/a.jpg','sha256':hashlib.sha256(raw).hexdigest()}}
            class App:
                root=Path(td)
                def rows(self,_):return [row]
                def setting(self,_):return {}
            class Client:
                def get(self,*args):return args[0],'image/jpeg',raw
            before=copy.deepcopy(row)
            with patch('cloud_v1.PublicClient',Client):
                hydrate(App(),set())
                self.assertFalse((Path(td)/'media/a.jpg').exists())
                hydrate(App(),{'asset'})
            self.assertEqual((Path(td)/'media/a.jpg').read_bytes(),raw)
            self.assertEqual(row,before)
    def test_batches_fit_existing_six_image_guard(self):
        from nine_image_ai import batches
        self.assertEqual([len(x) for x in batches(list(range(10)))],[5,5])
        self.assertEqual([len(x) for x in batches(list(range(9)))],[5,4])
    def test_missing_visual_evidence_fails(self):
        from nine_image_ai import check_visual
        from model_adapter import AIUnavailable
        with self.assertRaises(AIUnavailable):check_visual({'assets':[]},['one'])
    def test_quality_rejected_never_counted(self):
        from nine_image_ai import check_visual
        from model_adapter import AIUnavailable
        with self.assertRaises(AIUnavailable):check_visual({'assets':[{'asset_id':'one','quality_ok':False,'project_relevant':True,'description':'bad'}]},['one'])
    def test_all_review_batches_required(self):
        from nine_image_ai import combine_reviews
        from model_adapter import AIUnavailable
        yes={'approved':True,'issues':[],'reviewed_asset_ids':['a'],'confidence':.9}
        with self.assertRaises(AIUnavailable):combine_reviews([yes],['a','b'])
        with self.assertRaises(AIUnavailable):combine_reviews([yes,yes],['a'])
        no=dict(yes,issues=[{'category':'content_quality','message':'fragmented copy','asset_ids':[]}],reviewed_asset_ids=['b'])
        with self.assertRaisesRegex(AIUnavailable,'independent_review_not_passed'):combine_reviews([yes,no],['a','b'])
        self.assertTrue(combine_reviews([yes,dict(yes,reviewed_asset_ids=['b'])],['a','b'])['approved'])

    def test_out_of_scope_review_findings_do_not_block_internal_review(self):
        from nine_image_ai import combine_reviews
        review={'approved':False,'issues':[{'category':'rights_pending','message':'manual Owner decision','asset_ids':[]},
                                           {'category':'source_attribution','message':'not reviewed here','asset_ids':[]}],
                'reviewed_asset_ids':['a'],'confidence':.8}
        result=combine_reviews([review],['a'])
        self.assertTrue(result['approved'])
        self.assertEqual(result['issues'],[])

    def test_unexplained_review_rejection_is_not_reported_as_a_content_failure(self):
        from nine_image_ai import combine_reviews
        from model_adapter import AIUnavailable
        review={'approved':False,'issues':[],'reviewed_asset_ids':['a'],'confidence':.8}
        with self.assertRaisesRegex(AIUnavailable,'invalid_independent_review'):
            combine_reviews([review],['a'])

    def test_image_text_mismatch_remains_a_blocking_review_issue(self):
        from nine_image_ai import combine_reviews
        from model_adapter import AIUnavailable
        review={'approved':True,'issues':[{'category':'image_text_mismatch','message':'copy says rendering; image is a photograph','asset_ids':['a']}],
                'reviewed_asset_ids':['a'],'confidence':.8}
        with self.assertRaisesRegex(AIUnavailable,'independent_review_not_passed'):
            combine_reviews([review],['a'])

    def test_per_copy_review_schema_is_normalized_without_weakening_checks(self):
        from nine_image_ai import combine_reviews
        from six_project_production import blocking_review_issues as production_blocking_review_issues
        from model_adapter import AIUnavailable
        copies={'copies':[{'copy_id':'copy_1','approved':True,'issues':[],'reviewed_asset_ids':['a'],'confidence':.9},
                          {'copy_id':'copy_2','approved':True,'issues':[],'reviewed_asset_ids':['a'],'confidence':.8}]}
        self.assertEqual(combine_reviews([copies],['a'])['reviewed_asset_ids'],['a'])
        self.assertEqual(production_blocking_review_issues(copies),[])
        mismatch={'copies':[dict(copies['copies'][0],issues=[{'category':'image_text_mismatch','message':'contradiction','asset_ids':['a']}]),
                            copies['copies'][1]]}
        with self.assertRaisesRegex(AIUnavailable,'independent_review_not_passed'):
            combine_reviews([mismatch],['a'])
        malformed={'copies':[copies['copies'][0],dict(copies['copies'][1],reviewed_asset_ids=[])]}
        with self.assertRaisesRegex(AIUnavailable,'independent_review_coverage_mismatch'):
            combine_reviews([malformed],['a'])

    def test_review_recomposition_cannot_change_visual_or_evidence_fields(self):
        from six_project_production import validate_review_recomposition,shared_visual_package
        from model_adapter import AIUnavailable
        ids=[f'a{i}' for i in range(9)]
        platforms={pl:{'title':pl,'body':'original copy','attribution':'source','source_url':'https://example.com',
                       'asset_ids':ids.copy(),'image_order':ids.copy(),'cover_asset':ids[0],
                       'fact_ids':['f'],'platform':pl,'rule_version':'v1','hashtags':['建筑']}
                   for pl in ('douyin','xiaohongshu')}
        package=shared_visual_package(platforms)
        data={'eligible_projects':[{'id':'p','assets':[{'id':x} for x in ids],'facts':[{'id':'f'}],
                                    'templates':{pl:{'rule_version':'v1','attribution':'source','source_url':'https://example.com'} for pl in platforms}}]}
        revised={'selected_project':'p','reason':'reviewed','risks':[],'confidence':.8,
                 'platforms':{pl:{**draft,'title':'revised','body':'revised copy'} for pl,draft in platforms.items()}}
        validate_review_recomposition(revised,platforms,package,'p',data)
        self.assertEqual(revised['visual_package'],package)
        changed={'selected_project':'p','reason':'reviewed','risks':[],'confidence':.8,
                 'platforms':{pl:{**draft,'title':'revised','body':'revised copy'} for pl,draft in platforms.items()}}
        changed['platforms']['douyin']['cover_asset']=ids[1]
        with self.assertRaisesRegex(AIUnavailable,'review_recompose_changed_locked_fields'):
            validate_review_recomposition(changed,platforms,package,'p',data)

if __name__=='__main__':unittest.main()
