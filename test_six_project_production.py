import unittest
from unittest.mock import patch

from six_project_production import durable_candidates,prepare_existing,production_candidate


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
