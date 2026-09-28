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
    revisions=[{'content_id':cid,'platform':pl,'version':1,'created_at':'2026-09-28T00:00:00Z','data':json.dumps(d)}
               for cid in ('content-one','content-two') for pl,d in drafts.items()]
    review_rows=[{'content_id':'content-one','platform':pl,'version':1,'created_at':'2026-09-28T00:01:00Z',
                  'data':json.dumps({'internal_production_status':'blocked','hard_blocks':[{'code':'facts'}]})}
                 for pl in drafts]
    raw={'state':{'live_ai':{'tables':[
        {'name':'reviews','rows':review_rows},{'name':'publish_jobs','rows':[]},
        {'name':'revisions','rows':revisions},{'name':'ai_decisions','rows':[decision]},
        {'name':'weekly_plans','rows':[{'id':'week-2026-09-28','week_start':'2026-09-28','state':'production_complete'},
                                      {'id':'week-2026-10-05-batch-a1b2c3d4e5f6','week_start':'2026-10-05','state':'production_complete'}]},
        {'name':'manual_weekly_batches','rows':[{'plan_id':'week-2026-10-05-batch-a1b2c3d4e5f6','request_id':'unit-request-12345678'}]},
        {'name':'weekly_slots','rows':[{'plan_id':'week-2026-09-28','content_id':'content-one','day':'2026-09-28',
            'role':'primary','status':'production_complete','project_id':'project-one','reused':0},
            {'plan_id':'week-2026-10-05-batch-a1b2c3d4e5f6','content_id':'content-two','day':'2026-10-05',
             'role':'primary','status':'production_complete','project_id':'project-one'}]},
    ]}}}
    return raw,[{'id':'project-one','name':'Project One'}],ids


def test_content_library_uses_independent_review_and_shared_visual_package():
    raw,projects,ids=_state()
    item=content_library(raw,projects)[0]
    assert item['reviews']=={'douyin':{'status':'passed','version':1,'review_source':'independent_review'},
                             'xiaohongshu':{'status':'passed','version':1,'review_source':'independent_review'}}
    assert item['visual_package']=={'asset_ids':ids,'image_order':ids,'cover_asset':ids[0],'platform_overrides':{}}
    assert item['reused'] is False
    assert all('asset_ids' not in draft and 'cover_asset' not in draft for draft in item['drafts'].values())


def test_invalid_copy_does_not_hide_existing_canonical_cover_or_image_order():
    raw,projects,ids=_state(bad_copy=True)
    item=content_library(raw,projects)[0]
    assert item['visual_package']['cover_asset']==ids[0]
    assert item['visual_package']['image_order']==ids
    assert 'xiaohongshu' not in item['drafts']


def test_legacy_platform_order_differences_do_not_create_visual_overrides():
    raw,projects,ids=_state()
    tables=raw['state']['live_ai']['tables']
    revisions=next(t['rows'] for t in tables if t['name']=='revisions')
    xhs=next(r for r in revisions if r['platform']=='xiaohongshu')
    draft=json.loads(xhs['data']);draft['asset_ids']=list(reversed(ids));draft['cover_asset']=ids[-1]
    xhs['data']=json.dumps(draft)
    item=content_library(raw,projects)[0]
    assert item['visual_package']['asset_ids']==ids
    assert item['visual_package']['image_order']==ids
    assert item['visual_package']['platform_overrides']=={}


def test_persisted_shared_package_and_explicit_override_are_authoritative():
    raw,projects,ids=_state()
    tables=raw['state']['live_ai']['tables']
    package={'asset_ids':ids,'image_order':ids,'cover_asset':ids[0],
             'platform_overrides':{'xiaohongshu':{'asset_ids':ids,'image_order':list(reversed(ids)),'cover_asset':ids[0]}}}
    tables.append({'name':'content_visual_packages','rows':[{'content_id':'content-two','data':json.dumps(package)}]})
    item=content_library(raw,projects)[0]
    assert item['visual_package']==package


def test_content_inventory_keeps_latest_batch_for_duplicate_project():
    raw,projects,_=_state()
    items=content_library(raw,projects)
    assert len(items)==1
    manual=items[0]
    assert (manual['batch_label'],manual['batch_start'],manual['batch_end'])==('Manual','2026-10-05','2026-10-11')


def test_content_inventory_keeps_owner_approved_reuse():
    raw,projects,_=_state()
    slots=next(t['rows'] for t in raw['state']['live_ai']['tables'] if t['name']=='weekly_slots')
    slots[0]['reused']=1
    assert len(content_library(raw,projects))==2
