import json
import unittest
from cloud_cockpit_snapshot import content_library

class ContentLibraryTests(unittest.TestCase):
    def test_only_final_slot_revisions_enter_immutable_inventory(self):
        draft={'title':'Final title','body':'Final body','asset_ids':[f'a{i}' for i in range(9)],'cover_asset':'a0','hashtags':['design']}
        tables={'weekly_slots':[{'plan_id':'week-a','content_id':'content-a','day':'2026-09-28','role':'primary','status':'production_complete','project_id':'p'},
                                {'plan_id':'week-b','content_id':'content-b','day':'2026-10-05','role':'primary','status':'production_complete','project_id':'p'},
                                {'plan_id':'week-b','content_id':'no-final','day':'2026-10-05','role':'backup','status':'production_complete','project_id':'p'}],
                'revisions':[{'content_id':'content-a','platform':'douyin','version':1,'created_at':'1','data':json.dumps(draft)},
                             {'content_id':'content-b','platform':'douyin','version':1,'created_at':'2','data':json.dumps(draft)},
                             {'content_id':'no-final','platform':'douyin','version':1,'created_at':'3','data':json.dumps({'title':'metadata only'})}],
                'reviews':[{'content_id':'content-a','platform':'douyin','version':1,'data':json.dumps({'internal_production_status':'complete','image_check':{'status':'sufficient_for_semantic_review'},'hard_blocks':[]})}],
                'publish_jobs':[{'id':8,'content_id':'content-a','platform':'douyin','state':'published','published_at':'2026-09-29T01:00:00Z','permalink':'https://douyin.com/x','external_id':None}]}
        projects=[{'id':'p','name':'A long project name'}]
        rows=content_library({'state':{'live_ai':{'tables':[{'name':k,'rows':v} for k,v in tables.items()]}}},projects)
        self.assertEqual([r['content_id'] for r in rows],['content-a','content-b'])
        self.assertEqual(rows[0]['reviews']['douyin']['status'],'passed')
        self.assertEqual(rows[0]['publish']['douyin'][0]['state'],'published')
        self.assertEqual(rows[1]['project_name'],'A long project name')
        self.assertEqual(rows[1]['drafts']['douyin']['asset_ids'],draft['asset_ids'])

if __name__=='__main__':unittest.main()
