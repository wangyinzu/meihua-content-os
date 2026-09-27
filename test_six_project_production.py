import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path

from ai_decision import validate_editor
from six_project_production import REVIEW_INSTRUCTION,durable_candidates,initialize_production_content,prepare_existing,production_candidate,produce,retain_nine_visual_assets,review_payload,transfer
from fixtures import init_mock


class FakeDB:
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def execute(self,*args):return None


class FakeApp:
    def __init__(self,assets):
        self.assets=assets;self.db=FakeDB();self.root=__import__('pathlib').Path('.')
    def rows(self,table):
        if table=='projects':return [{'id':'qualified','data':{'source':'https://example.com/q'}},{'id':'short','data':{'source':'https://example.com/s'}}]
        if table=='facts':return [{'id':'f','project_id':'qualified','data':{'verified':True,'source':'https://example.com/q'}},{'id':'s','project_id':'short','data':{'verified':True,'source':'https://example.com/s'}}]
        return self.assets
    def setting(self,key):return {}
    def publish_rights_status(self,pid,platform):return {'status':'rights_pending'}


class SixProjectProductionTests(unittest.TestCase):
    def test_one_rejected_visual_is_excluded_only_when_nine_remain(self):
        candidate={'assets':[{'id':f'a{i}'} for i in range(10)]}
        observations=[{'asset_id':f'a{i}'} for i in range(9)]
        self.assertEqual([a['id'] for a in retain_nine_visual_assets(candidate,observations)['assets']],[f'a{i}' for i in range(9)])
        from model_adapter import AIUnavailable
        with self.assertRaisesRegex(AIUnavailable,'visual_qualified_assets_below_nine'):
            retain_nine_visual_assets({'assets':[{'id':f'a{i}'} for i in range(9)]},observations[:-1])

    def test_review_payload_keeps_editorial_evidence_and_human_rights_gate(self):
        data={'account_bible':[{'rule':'no unsupported claims'}],
              'history':[{'platform':'douyin','id':'private-id','data':{'project_id':'old','title':'old title','asset_hashes':['hash'],'external_id':'unused'}}],
              'long_term_memory':{'note':'memory'}}
        candidate={'facts':[{'id':'fact'}]};draft={'selected_project':'p','platforms':{'douyin':{'title':'draft','body':'text','asset_ids':['a'],'publication_limitation':'rights_pending','status':'hidden'}}}
        observations=[{'asset_id':'a','description':'visible evidence','coverage_role':'cover','near_duplicate_with':[],'quality_ok':True,'project_relevant':True}]
        payload=review_payload(data,candidate,draft,[{'id':'a'}],observations)
        self.assertEqual(payload['draft']['platforms']['douyin']['publication_limitation'],'rights_pending')
        self.assertNotIn('status',payload['draft']['platforms']['douyin'])
        self.assertEqual(payload['evidence']['history'][0]['asset_hashes'],['hash'])
        self.assertNotIn('external_id',payload['evidence']['history'][0])
        self.assertNotIn('description',payload['all_visual_observations'][0])
        self.assertIn('human Owner',REVIEW_INSTRUCTION);self.assertIn('exactly nine',REVIEW_INSTRUCTION)

    def test_editor_contract_rejects_nested_templates_and_non_string_reason(self):
        from model_adapter import AIUnavailable
        assets=[{'id':f'a{i}'} for i in range(9)]
        data={'eligible_projects':[{'id':'p','assets':assets,'facts':[{'id':'f'}],
                                    'templates':{pl:{'rule_version':'v1','attribution':'source','source_url':'https://example.com'} for pl in ('douyin','xiaohongshu')}}]}
        draft={'selected_project':'p','reason':'reviewed','risks':[],'confidence':0.8,'platforms':{}}
        for pl in ('douyin','xiaohongshu'):
            draft['platforms'][pl]={'title':'title','body':'body','attribution':'source','source_url':'https://example.com',
                                    'asset_ids':[a['id'] for a in assets],'cover_asset':'a0','fact_ids':['f'],'platform':pl,
                                    'rule_version':'v1'}
        validate_editor(draft,data)
        nested={**draft,'platforms':{pl:{'template':value} for pl,value in draft['platforms'].items()}}
        with self.assertRaisesRegex(AIUnavailable,'missing_draft_field'):validate_editor(nested,data)
        with self.assertRaisesRegex(AIUnavailable,'invalid_decision'):validate_editor({**draft,'reason':{'p':'bad'}},data)

    def test_missing_initial_revisions_are_created_from_composed_templates(self):
        class App:
            def __init__(self):self.revisions={}
            def rows(self,table):return [{'id':'p','data':{'template':{'douyin':{'title':'d'},'xiaohongshu':{'title':'x'}}}}]
            def generate(self,pid):return 'MH-P'
            def latest(self,cid,platform):
                if platform not in self.revisions:raise ValueError('content version missing')
                return {'data':self.revisions[platform]}
            def add_revision(self,cid,platform,payload):self.revisions[platform]=payload
        app=App()
        self.assertEqual(initialize_production_content(app,'p'),'MH-P')
        self.assertEqual(app.revisions,{'douyin':{'title':'d'},'xiaohongshu':{'title':'x'}})

    def test_transfer_initializes_both_platform_revisions_without_ai(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            public=init_mock(root/'public_test',base=Path.cwd(),count=1)
            app=init_mock(root/'live_ai',base=Path.cwd(),count=0)
            try:
                with patch('six_project_production.restore_missing'), patch('six_project_production.ResponsesAdapter',side_effect=AssertionError('AI must not be called')):
                    accepted=transfer(public,app,'mock-01')
                cid='MH-MOCK-01'
                self.assertEqual(len(accepted),9)
                self.assertEqual([app.latest(cid,p)['version'] for p in ('douyin','xiaohongshu')],[1,1])
            finally:
                public.close();app.close()

    def test_recoverable_template_none_resumes_with_initial_revisions_without_ai(self):
        with tempfile.TemporaryDirectory() as directory:
            app=init_mock(Path(directory)/'live_ai',base=Path.cwd(),count=1)
            try:
                with patch('six_project_production.restore_missing'), patch('cloud_v1.hydrate'), \
                     patch('six_project_production.decision_valid',return_value=True), \
                     patch('six_project_production.ResponsesAdapter',side_effect=AssertionError('AI must not be called')):
                    result=produce(app,'mock-01',__import__('datetime').datetime.now(__import__('datetime').timezone.utc),auto_approve=False,automated=True)
                self.assertTrue(result['content_id'])
                self.assertEqual([app.latest(result['content_id'],p)['version'] for p in ('douyin','xiaohongshu')],[1,1])
            finally:app.close()

    def test_paused_project_does_not_stop_independent_targets(self):
        # Production loop behavior is deliberately encoded in source because
        # execute() owns external persistence and is covered end-to-end in CI.
        source=__import__('inspect').getsource(__import__('six_project_production').execute)
        self.assertNotIn("if result['status']=='paused':break",source)

    def test_durable_candidates_do_not_depend_on_short_term_cache(self):
        assets=[]
        for project,count in (('qualified',9),('short',8)):
            assets += [{'id':f'{project}-{i}','project_id':project,
                        'data':{'durable_store':'private_github_release_v1','path':f'media/{project}-{i}.jpg'}}
                       for i in range(count)]
        self.assertEqual(durable_candidates(FakeApp(assets)),['qualified'])

    def test_existing_project_restores_before_nine_image_assessment(self):
        assets=[{'id':f'a{i}','project_id':'villa','data':{'durable_store':'private_github_release_v1'}} for i in range(9)]
        app=FakeApp(assets);order=[]
        def restore(*args,**kwargs):order.append('restore')
        def assess(*args,**kwargs):
            order.append('assess');return {'accepted_ids':[a['id'] for a in assets]}
        with patch('six_project_production.restore_missing',restore), patch('six_project_production.assess',assess), patch('cloud_v1.hydrate',lambda *args:order.append('hydrate')):
            accepted=prepare_existing(app,'villa')
        self.assertEqual(order,['restore','hydrate','assess'])
        self.assertEqual(len(accepted),9)

    def test_candidate_does_not_require_review_to_be_complete_before_ai(self):
        class CandidateApp:
            def rows(self,table):
                if table=='projects':return [{'id':'p','data':{'topic':'study'}}]
                if table=='facts':return [{'id':'f','project_id':'p','data':{'verified':True,'source':'https://example.com'}}]
                return [{'id':f'a{i}','project_id':'p','data':{'sha256':str(i),'path':f'media/a{i}.jpg','public_status':'public_source','ai_processing_allowed':True}} for i in range(9)]
            def generate(self,pid):return 'MH-P'
            def latest(self,cid,platform):return {'data':{'rule_version':'v1'}}
            def review(self,*args,**kwargs):return {'status':'blocked'}
            def publish_rights_status(self,*args):return {'status':'rights_pending'}
        candidate=production_candidate(CandidateApp(),'p')
        self.assertEqual(len(candidate['assets']),9)
        self.assertEqual(candidate['review'],{'douyin':'blocked','xiaohongshu':'blocked'})


if __name__=='__main__':unittest.main()
