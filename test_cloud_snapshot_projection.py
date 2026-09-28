import json

from cloud_cockpit_snapshot import content_library


def _state(bad_copy=False):
    ids=[f'asset-{i}' for i in range(9)]
    drafts={pl:{'title':pl+' title','body':'A clear description of the visible room.',
                'hashtags':['a','b','c','d','e'],'asset_ids':ids,'cover_asset':ids[0]}
             for pl in ('douyin','xiaohongshu')}
    if bad_copy:drafts['xiaohongshu']['body']='公开来源页面标题：internal only'
    review={'approved':True,'issues':[],'reviewed_asset_ids':ids}
    decision={'environment':'production','task':'daily','at':'2026-09-28T01:00:00Z',
              'input_refs':json.dumps({'project_evidence':{'project-one':'hash'}}),
              'result':json.dumps({'independent_review':review,'platforms':drafts})}
    revisions=[{'content_id':'content-one','platform':pl,'version':1,'created_at':'2026-09-28T00:00:00Z','data':json.dumps(d)}
               for pl,d in drafts.items()]
    review_rows=[{'content_id':'content-one','platform':pl,'version':1,'created_at':'2026-09-28T00:01:00Z',
                  'data':json.dumps({'internal_production_status':'blocked','hard_blocks':[{'code':'facts'}]})}
                 for pl in drafts]
    raw={'state':{'live_ai':{'tables':[
        {'name':'reviews','rows':review_rows},{'name':'publish_jobs','rows':[]},
        {'name':'revisions','rows':revisions},{'name':'ai_decisions','rows':[decision]},
        {'name':'weekly_slots','rows':[{'plan_id':'week-2026-09-28','content_id':'content-one','day':'2026-09-28',
             'role':'primary','status':'production_complete','project_id':'project-one'}]},
    ]}}}
    return raw,[{'id':'project-one','name':'Project One'}],ids


def test_content_library_uses_independent_review_and_shared_visual_package():
    raw,projects,ids=_state()
    item=content_library(raw,projects)[0]
    assert item['reviews']=={'douyin':{'status':'passed','version':1,'review_source':'independent_review'},
                             'xiaohongshu':{'status':'passed','version':1,'review_source':'independent_review'}}
    assert item['visual_package']=={'asset_ids':ids,'image_order':ids,'cover_asset':ids[0],'platform_overrides':{}}
    assert all('asset_ids' not in draft and 'cover_asset' not in draft for draft in item['drafts'].values())


def test_invalid_copy_does_not_hide_existing_canonical_cover_or_image_order():
    raw,projects,ids=_state(bad_copy=True)
    item=content_library(raw,projects)[0]
    assert item['visual_package']['cover_asset']==ids[0]
    assert item['visual_package']['image_order']==ids
    assert 'xiaohongshu' not in item['drafts']
