"""Read existing private state and reuse Control Center projection, without running business tasks."""
import copy,json,subprocess,tempfile,base64,os,re
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from control_center import projection
REPO='wangyinzu/meihua-content-os'
def gh(path,*args):
 p=subprocess.run(['gh','api',f'repos/{REPO}/{path}',*args],capture_output=True,text=True,timeout=30)
 if p.returncode:raise RuntimeError('snapshot_github_read_failed')
 return json.loads(p.stdout)

def public_inventory(raw):
 tables={t['name']:t['rows'] for t in raw['state'].get('public_mock',{}).get('tables',[])}
 live={t['name']:t['rows'] for t in raw['state'].get('live_ai',{}).get('tables',[])}
 live_projects={r['id']:json.loads(r['data']) for r in live.get('projects',[])}
 live_assets={};live_licenses={}
 for r in live.get('assets',[]):live_assets.setdefault(r['project_id'],[]).append({'id':r['id'],'project_id':r['project_id'],'data':json.loads(r['data'])})
 for r in live.get('licenses',[]):live_licenses.setdefault(r['project_id'],[]).append({'id':r['id'],'project_id':r['project_id'],'data':json.loads(r['data'])})
 from rights_policy import clearance
 settings={r['key']:json.loads(r['value']) for r in tables.get('settings',[]) if r.get('key') and r.get('value')}
 restrictions=settings.get('source_restrictions') or {}
 facts={}
 for row in tables.get('facts',[]):facts.setdefault(row['project_id'],[]).append(json.loads(row['data']))
 assets={};asset_data={}
 for row in tables.get('assets',[]):
  data=json.loads(row['data'])
  if data.get('durable_store')!='private_github_release_v1':continue
  asset_data[row['id']]=data
  assets.setdefault(row['project_id'],[]).append({'id':row['id'],'project_id':row['project_id'],'pixels':data.get('pixels'),'excluded':data.get('editorial_exclusion'),'visual':None,'available':True,'durable_asset_id':data.get('durable_asset_id')})
 projects=[]
 for row in tables.get('projects',[]):
  durable=assets.get(row['id'],[])
  if len([a for a in durable if not a.get('excluded')])<9:continue
  data=json.loads(row['data']);source=data.get('source');pid=row['id']
  fact_rows=[f for f in facts.get(pid,[]) if f.get('verified') is True and f.get('source')]
  if not source or not source.startswith('https://') or not fact_rows or source in restrictions:continue
  if any(asset_data[a['id']].get('usage_restriction') in ('explicit_prohibition','paid_license_required','takedown') for a in durable if not a.get('excluded')):continue
  project=live_projects.get(pid,data);project_assets=live_assets.get(pid) or [{'id':a['id'],'data':a} for a in durable]
  rights_by_platform={pl:clearance(pid,pl,project,project_assets,live_licenses.get(pid,[]),live.get('publish_rights_approvals',[])) for pl in ('douyin','xiaohongshu')}
  projects.append({'id':row['id'],'name':data.get('name') or data.get('title') or row['id'],'topic':'公开素材项目','medium':data.get('medium'),'source':source,'assets':durable,
                   'facts':[{k:f[k] for k in ('value','verified','source') if k in f} for f in fact_rows],
                   'inventory_class':'production_candidate_inventory',
                   'rights_status':'publish_cleared' if all(x['status']=='publish_cleared' for x in rights_by_platform.values()) else 'rights_pending',
                   'rights_by_platform':{pl:x['status'] for pl,x in rights_by_platform.items()},
                   'publishable':all(x['status']=='publish_cleared' for x in rights_by_platform.values())})
 return projects

def merge_inventory(projects,inventory):
 by_project={p['id']:p for p in projects}
 for durable in inventory:
  current=by_project.get(durable['id'])
  if not current:
   projects.append(durable);by_project[durable['id']]=durable;continue
  for key in ('inventory_class','rights_status','rights_by_platform','publishable'):
   current[key]=durable.get(key)
  by_asset={a['id']:a for a in current.get('assets',[])}
  for stored in durable['assets']:
   asset=by_asset.get(stored['id'])
   if asset:
    asset['durable_asset_id']=stored['durable_asset_id'];asset['available']=True
    if not asset.get('pixels'):asset['pixels']=stored.get('pixels')
   else:current.setdefault('assets',[]).append(stored)
 return projects

def decoded(value):
 return json.loads(value) if isinstance(value,str) else value

def content_library(raw,projects):
 tables={t['name']:t['rows'] for t in raw['state']['live_ai']['tables']}
 plans={row['id']:row for row in tables.get('weekly_plans',[])}
 manual={row['plan_id'] for row in tables.get('manual_weekly_batches',[])}
 slot_updates={}
 for event in tables.get('events',[]):
  if event.get('kind')!='weekly_slot_updated':continue
  value=decoded(event['data']);key=(value.get('plan_id'),value.get('day'),value.get('role'))
  slot_updates[key]=max(slot_updates.get(key,''),event.get('created_at') or '')
 shared_visuals={row['content_id']:decoded(row['data']) for row in tables.get('content_visual_packages',[])}
 revisions={}
 jobs={}
 for row in tables.get('publish_jobs',[]):
  jobs.setdefault((row['content_id'],row['platform']),[]).append({k:row.get(k) for k in ('id','state','published_at','permalink','external_id')})
 for row in sorted(tables.get('revisions',[]),key=lambda r:r['created_at']):
  data=decoded(row['data']);package=shared_visuals.get(row['content_id'])
  if package:
   visual=package.get('platform_overrides',{}).get(row['platform'],package)
   data.update({k:visual[k] for k in ('asset_ids','image_order','cover_asset') if k in visual})
  revisions[(row['content_id'],row['platform'])]=data
 decisions={}
 for row in tables.get('ai_decisions',[]):
  if row.get('environment')!='production':continue
  refs=decoded(row.get('input_refs') or {});result=decoded(row.get('result') or {})
  review=result.get('independent_review')
  if not isinstance(review,dict):continue
  for project_id in (refs.get('project_evidence') or {}):
   if project_id not in decisions or decisions[project_id]['at']<row['at']:
    decisions[project_id]={'at':row['at'],'review':review,'platforms':result.get('platforms') or {}}
 names={p['id']:p['name'] for p in projects};library=[]
 completed=('production_complete','rights_pending','needs_approval','ready_to_publish')
 for slot in tables.get('weekly_slots',[]):
  if slot['status'] not in completed:continue
  plan=plans.get(slot['plan_id'],{});start=plan.get('week_start')
  end=(date.fromisoformat(start)+timedelta(days=6)).isoformat() if start else None
  drafts={};review_statuses={};publish_statuses={};visuals={};revision_data={}
  for platform in ('douyin','xiaohongshu'):
   key=(slot.get('content_id'),platform);data=revisions.get(key)
   if not data:continue
   revision_data[platform]=data
   version=next((r.get('version') for r in sorted(tables.get('revisions',[]),key=lambda r:r['created_at'],reverse=True) if (r['content_id'],r['platform'])==key),None)
   ids=data.get('asset_ids',[])
   if isinstance(ids,list) and len(ids)>=9 and len(ids)==len(set(ids)) and data.get('cover_asset') in ids:
    visuals[platform]={'asset_ids':ids,'image_order':ids,'cover_asset':data.get('cover_asset')}
   if not isinstance(data.get('title'),str) or not isinstance(data.get('body'),str):continue
   decision=decisions.get(slot.get('project_id')) or {}
   result_review=decision.get('review') or {}
   decision_matches=decision.get('platforms',{}).get(platform)==data
   reviewed=set(result_review.get('reviewed_asset_ids') or [])
   issues=result_review.get('issues') or []
   blocking=any(isinstance(i,dict) and i.get('category') in ('image_text_mismatch','content_quality') for i in issues)
   passed=decision_matches and result_review.get('approved') is True and not blocking and set(ids).issubset(reviewed)
   failed=decision_matches and blocking
   review_statuses[platform]={'status':'passed' if passed else 'failed' if failed else 'missing','version':version,'review_source':'independent_review'}
   publish_statuses[platform]=jobs.get(key,[])
   if re.search(r'公开来源标题|来源页面标题|来源页面|公开来源页|根据素材|根据图片素材|素材来源页|生产流程',data['title']+'\n'+data['body'],re.I) or re.match(r'^这组图片',data['body'].strip()):continue
   drafts[platform]={k:data[k] for k in ('title','body','hashtags') if k in data}
  visual_package=shared_visuals.get(slot.get('content_id'))
  if not visual_package and visuals:
   base=visuals.get('douyin') or visuals['xiaohongshu']
   overrides={}
   for pl,data in revision_data.items():
    override=data.get('platform_visual_override')
    if override is True and pl in visuals:
     overrides[pl]=visuals[pl]
    elif isinstance(override,dict) and override.get('asset_ids') and override.get('cover_asset'):
     overrides[pl]={k:override[k] for k in ('asset_ids','image_order','cover_asset') if k in override}
     overrides[pl].setdefault('image_order',overrides[pl]['asset_ids'])
   visual_package={**base,'platform_overrides':overrides}
  updated=slot_updates.get((slot['plan_id'],slot['day'],slot['role'])) or max((r['created_at'] for r in tables.get('revisions',[]) if r['content_id']==slot.get('content_id')),default=None)
  library.append({'plan_id':slot['plan_id'],'content_id':slot['content_id'],'day':slot['day'],'role':slot['role'],'ordinal':slot.get('ordinal'),'updated_at':updated,'status':slot['status'],'reused':bool(slot.get('reused',0)),'batch_label':'Manual' if slot['plan_id'] in manual else 'Auto Weekly','batch_start':start,'batch_end':end,'project_id':slot['project_id'],'project_name':names.get(slot['project_id'],slot['project_id']),'visual_package':visual_package,'drafts':drafts,'reviews':review_statuses,'publish':publish_statuses})
 latest={};reused=[]
 for item in library:
  if item['reused']:
   reused.append(item);continue
  plan=plans.get(item['plan_id'],{})
  generated=plan.get('started_at') or plan.get('created_at') or plan.get('week_start') or ''
  key=(generated,item['day'],item['plan_id'])
  previous=latest.get(item['project_id'])
  if previous is None or key>(previous[0],previous[1]['day'],previous[1]['plan_id']):
   latest[item['project_id']]=(generated,item)
 return sorted([*reused,*(item for _,item in latest.values())],key=lambda x:(x['day'],x['role']!='primary',x['plan_id']))

def today_summary(raw,library):
 tables={t['name']:t['rows'] for t in raw['state']['live_ai']['tables']}
 plans=tables.get('weekly_plans',[])
 recent=sorted(library,key=lambda item:(item.get('updated_at') or '',item['day'],item.get('content_id') or ''),reverse=True)
 summary={'batch':None,'latest_completed_content_ids':[item['content_id'] for item in recent[:4]]}
 if not plans:return summary
 plan=max(plans,key=lambda row:(row.get('updated_at') or row.get('created_at') or row.get('week_start') or '',row['id']))
 slots=[row for row in tables.get('weekly_slots',[]) if row['plan_id']==plan['id']]
 completed={'production_complete','rights_pending','needs_approval','ready_to_publish'}
 start=plan['week_start'];end=(date.fromisoformat(start)+timedelta(days=6)).isoformat()
 summary['batch']={'id':plan['id'],'label':'Manual' if any(row['plan_id']==plan['id'] for row in tables.get('manual_weekly_batches',[])) else 'Auto Weekly',
                   'start':start,'end':end,'state':plan['state'],'updated_at':plan.get('updated_at'),
                   'total':14,'completed':sum(row['status'] in completed for row in slots),
                   'recoverable':sum(row['status'] in ('recoverable','failed') for row in slots),
                   'pending':sum(row['status']=='pending' for row in slots),'running':plan['state']=='producing'}
 return summary

def build():
 raw=gh('contents/business-state.json?ref=content-os-data','-H','Accept: application/vnd.github.raw+json')
 with tempfile.TemporaryDirectory() as td:
  root=Path(td);(root/'research').mkdir();(root/'research/control-center-business-state.json').write_text(json.dumps(raw),encoding='utf-8')
  state,_=projection(root)
 state.pop('binding',None);state.pop('runner',None)
 inventory=public_inventory(raw)
 merge_inventory(state['projects'],inventory)
 state['inventory']={'qualified_projects':len(inventory),'production_candidate_inventory':len(inventory),
                     'publish_cleared_inventory':sum(p['publishable'] for p in inventory),
                     'level':'Healthy' if len(inventory)>=30 else ('Low' if len(inventory)>=15 else 'Critical')}
 state['origin']['kind']='cloud_live';state['origin']['label']='云端持久化记录';state['origin']['writable']=False
 # Drop private execution payloads; keep presentation fields only.
 allowed='id at model task task_type state error_code input_tokens output_tokens total_tokens cached_tokens reasoning_tokens reasoning_effort latency_ms reserved_tokens reserved_cost budget_cost actual_cost estimated_cost usd_estimated_or_reserved run_id slot_key fallback attempt'.split()
 state['calls']=[{k:c[k] for k in allowed if k in c} for c in state['calls']]
 for p in state['projects']:
  p['facts']=[{k:f[k] for k in ('value','verified','source') if k in f} for f in p['facts']]
  for a in p['assets']:
   for k in ('sha256','origin','source_url'):a.pop(k,None)
 state['history']=[];state['notices']=[]
 tables={t['name']:t['rows'] for t in raw['state']['live_ai']['tables']}
 state['publish_jobs']=[{k:r.get(k) for k in ('id','content_id','platform','state','due_at','published_at','permalink','external_id')} for r in tables.get('publish_jobs',[])]
 state['review_records']=[{'content_id':r['content_id'],'platform':r['platform'],'version':r['version'],'created_at':r['created_at'],'status':json.loads(r['data']).get('status')} for r in tables.get('reviews',[])]
 state['content_library']=content_library(raw,state['projects'])
 state['today_summary']=today_summary(raw,state['content_library'])
 # Record recent production runs; authenticated live reads refresh these separately.
 try:runs=gh('actions/runs?per_page=30').get('workflow_runs',[])
 except RuntimeError:runs=[]
 names={'Weekly 14-candidate content cycle','Manual new 7-day content batch','Manual Weekly slot recovery'}
 state['cloud_runs']=[{k:run.get(k) for k in ('id','name','status','conclusion','created_at','updated_at')}|{'url':run.get('html_url')} for run in runs if run.get('name') in names][:3]
 # Existing private data remains in its original database/branch; this is a derived view.
 state['origin']['as_of']=datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
 state['origin']['read_at']=state['origin']['as_of']
 return state

def public_snapshot(view,previous,control,captured_at=None):
 captured_at=captured_at or datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
 cached={a['id']:a for p in previous.get('projects',[]) for a in p.get('assets',[])}
 projects=copy.deepcopy(view.get('projects',[]))
 for project in projects:
  for asset in project.get('assets',[]):
   old=cached.get(asset['id'],{})
   asset.pop('durable_asset_id',None)
   for key in ('public_image','original_image'):
    if old.get(key):asset[key]=old[key]
    else:asset.pop(key,None)
   asset['available']=bool(old.get('public_image'))
 controls=copy.deepcopy(view.get('controls',{}))
 controls.update(ai_enabled=control.get('ai_enabled'),autonomous_operation=control.get('autonomous_operation'),publishing_disabled=control.get('publishing_disabled') is True)
 out=copy.deepcopy(previous)
 out.update(projects=projects,content_library=copy.deepcopy(view.get('content_library',[])),today_summary=copy.deepcopy(view.get('today_summary')),weekly_plan=copy.deepcopy(view.get('weekly_plan')),journal=copy.deepcopy(view.get('journal',[])),inventory=copy.deepcopy(view.get('inventory',{})),calls=copy.deepcopy(view.get('calls',[])[-30:]),controls=controls,paused=control.get('paused'),status='Paused' if control.get('paused') else 'Snapshot',provider_status=view.get('provider_status','Unknown'),error=view.get('error'),retry_count=view.get('retry_count',0),recoverable=view.get('recoverable',False),production_records=[])
 out['origin']={**copy.deepcopy(view.get('origin',{})),'kind':'public_snapshot','label':'最近一次云端只读投影快照（非实时）','writable':False,'snapshot':True,'control_as_of':captured_at}
 out['autonomous_operation']={'enabled':control.get('autonomous_operation'),'changed_at':control.get('changed_at')}
 out['cloud_runs']=copy.deepcopy(view.get('cloud_runs',[]))
 return out
if __name__=='__main__':
 out=Path('cockpit-view.json');out.write_text(json.dumps(build(),ensure_ascii=False),encoding='utf-8')
