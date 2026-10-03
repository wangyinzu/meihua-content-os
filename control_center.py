"""Control Center: read projections over existing stores, no new business database or AI calls."""
import json,sqlite3,hashlib,secrets,os,re,mimetypes
from functools import lru_cache
from pathlib import Path
from datetime import datetime,timedelta,timezone
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from persistence import validate
ROOT=Path(__file__).resolve().parent
TABLES=('settings','projects','assets','facts','licenses','publish_rights_approvals','history','contents','revisions','reviews','queue','weekly_plans','weekly_slots','publish_jobs','events','ai_calls','ai_call_details','ai_decisions','content_memory','strategy_memory','experiments','snapshots','notices','leases','runtime_runs','definition_versions')

def decode(v):
    if not isinstance(v,str):return v
    try:return json.loads(v)
    except (ValueError,TypeError):return v

def clean(v):
    """Never serialize raw transport, prompts, credentials or private runtime configs."""
    if isinstance(v,dict):return {k:clean(x) for k,x in v.items() if not re.search(r'(?i)(secret|api.?key|authorization|token$|password|raw_response|request_payload|instructions|prompt)',k)}
    if isinstance(v,list):return [clean(x) for x in v]
    if isinstance(v,str):
        v=re.sub(r'data:image/[^\s\"]+','[image omitted]',v)
        v=re.sub(r'(?i)(Bearer\s+|sk-)[A-Za-z0-9._-]+','[redacted]',v)
        for k,x in os.environ.items():
            if re.search(r'(?i)(secret|token|key|password)',k) and len(x)>=8:v=v.replace(x,'[redacted]')
    return v

@lru_cache(maxsize=512)
def file_hash(path,mtime,size):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def rows(root,source):
    if source=='cloud':
        p=root/'research/control-center-business-state.json'
        if not p.exists():raise FileNotFoundError('云端快照尚未导入')
        data=validate(json.loads(p.read_text(encoding='utf-8')));state=data['state']['live_ai']
        return {t['name']:t['rows'] for t in state['tables'] if t['name'] in TABLES},state['configs'],{'kind':'cloud_snapshot','label':'云端验收快照 · 只读','checksum':data['sha256'],'writable':False}
    if source not in ('local','mock'):raise ValueError('Invalid source')
    base=root if source=='local' else root/'sandbox'
    if not (base/'content.sqlite').exists():raise FileNotFoundError('此环境尚无数据')
    db=sqlite3.connect((base/'content.sqlite').as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
    try:
        available={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        tables={k:[dict(r) for r in db.execute('SELECT * FROM '+k)] for k in TABLES if k in available}
    finally:db.close()
    configs={k:json.loads((base/k).read_text(encoding='utf-8')) for k in ('config.json','ai_config.json') if (base/k).exists()}
    return tables,configs,{'kind':source,'label':'本地生产库' if source=='local' else 'Mock 测试库','writable':True}

def projection(root,source='cloud'):
    t,cfg,origin=rows(root,source)
    settings={r['key']:decode(r['value']) for r in t.get('settings',[])}
    calls=[dict(r) for r in t.get('ai_calls',[])];details={r['call_id']:r for r in t.get('ai_call_details',[])};admit={r['call_id']:r for r in t.get('ai_call_admission',[])}
    for c in calls:
        c.update({k:v for k,v in details.get(c['id'],{}).items() if k!='call_id'})
        c['actual_cost']=c.get('cost') if c.get('cost_source')=='provider_reported_usd' else None
        c['estimated_cost']=c.get('cost') if c.get('cost_source')=='configured_rate_estimate' else None
        c['usd_estimated_or_reserved']=c.get('budget_cost') if c.get('budget_cost') is not None else c.get('reserved_cost')
        a=admit.get(c['id'],{});c.update({k:a.get(k) for k in ('content_id','task_type','trigger_source','manual_override','input_version')})
    calls.sort(key=lambda c:c['at'])
    events=t.get('events',[]);last_report={};last_report_at=None
    for e in reversed(events):
        if e['kind']=='nine_image_real_ai_result':last_report=decode(e['data']);last_report_at=e['created_at'];break
    assets=[];image_map={}
    for a in t.get('assets',[]):
        d=decode(a['data']);entry={'id':a['id'],'project_id':a['project_id'],'sha256':d.get('sha256'),'pixels':d.get('pixels'),'excluded':d.get('editorial_exclusion'),'source_url':d.get('source_url'),'origin':d.get('origin'),'visual':None,'available':False}
        for base in (root/'public-assets-test',root,root/'sandbox'):
            path=(base/d.get('path','')).resolve()
            if path.is_relative_to((base/'media').resolve()) and path.is_file() and file_hash(str(path),path.stat().st_mtime_ns,path.stat().st_size)==d.get('sha256'):
                entry['available']=True;image_map[a['id']]=path;break
        assets.append(entry)
    byid={a['id']:a for a in assets}
    for e in events:
        if e['kind']=='nine_image_inventory_and_review':
            check=decode(e['data']).get('live_villa_inventory',{})
            for rejected in check.get('rejected',[]):
                if rejected['asset_id'] in byid:byid[rejected['asset_id']]['excluded']={'reason':rejected['reason'],'basis':'recorded Review Gate image check'}
    for call in calls:
        a=admit.get(call['id'],{})
        if call['state']=='completed' and call['task']=='visual_analysis':
            result=decode(a.get('result')) or {}
            for v in result.get('assets',[]):
                if v.get('asset_id') in byid:byid[v['asset_id']]['visual']=v
    projects=[]
    for p in t.get('projects',[]):
        d=decode(p['data']);aa=[a for a in assets if a['project_id']==p['id']]
        name='Villa HA' if 'villa-ha' in d.get('source','') else ('Villa DR' if p['id']=='villa-dr' else d.get('name',p['id']))
        project_assets=[{'id':a['id'],'project_id':a['project_id'],'data':decode(a['data'])} for a in t.get('assets',[]) if a['project_id']==p['id']]
        project_licenses=[{'id':l['id'],'project_id':l['project_id'],'data':decode(l['data'])} for l in t.get('licenses',[]) if l['project_id']==p['id']]
        from rights_policy import clearance
        rights_by_platform={pl:clearance(p['id'],pl,d,project_assets,project_licenses,t.get('publish_rights_approvals',[])) for pl in ('douyin','xiaohongshu')}
        facts=[decode(f['data']) for f in t.get('facts',[]) if f['project_id']==p['id']]
        durable=sum(a['data'].get('durable_store')=='private_github_release_v1' and not a['data'].get('editorial_exclusion') for a in project_assets)
        candidate=durable>=9 and any(f.get('verified') is True and f.get('source') for f in facts)
        projects.append({'id':p['id'],'name':name,'topic':d.get('topic'),'medium':d.get('medium'),'source':d.get('source'),'assets':aa,'facts':facts,
                         'inventory_class':'production_candidate_inventory' if candidate else None,
                         'rights_status':'publish_cleared' if all(x['status']=='publish_cleared' for x in rights_by_platform.values()) else 'rights_pending',
                         'rights_by_platform':{pl:x['status'] for pl,x in rights_by_platform.items()},
                         'publishable':bool(candidate and all(x['status']=='publish_cleared' for x in rights_by_platform.values()))})
    selected=next((p for p in projects if sum(bool(a['visual']) for a in p['assets'])>=9),None)
    if not selected:selected=next((p for p in projects if len(p['assets'])>=9),projects[0] if projects else None)
    cid=next((x['id'] for x in t.get('contents',[]) if selected and x['project_id']==selected['id']),None)
    previews={};gate=last_report.get('review',{})
    # Only an actual completed report can provide final drafts; templates are not AI output.
    if last_report.get('status') in ('needs_approval','production_complete') and last_report.get('preview') and all(len(d.get('asset_ids',[]))>=9 and gate.get(pl,{}).get('image_check',{}).get('effective_count',0)>=9 for pl,d in last_report['preview'].items()):previews=last_report['preview']
    def event_time(value):
        if not value:return datetime.min.replace(tzinfo=timezone.utc)
        try:parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        except (TypeError,ValueError):return datetime.min.replace(tzinfo=timezone.utc)
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    latest_error=last_report.get('error');latest_error_at=last_report_at
    if calls and calls[-1].get('state')=='failed' and calls[-1].get('error_code'):
        if event_time(calls[-1].get('at'))>=event_time(latest_error_at):
            latest_error=calls[-1]['error_code'];latest_error_at=calls[-1].get('at')
    success_times=[event_time(c.get('at')) for c in calls if c.get('state')=='completed']
    for e in events:
        if e.get('kind')!='weekly_plan_checkpoint':continue
        checkpoint=decode(e.get('data')) or {}
        if checkpoint.get('state')=='production_complete' and checkpoint.get('failed',0)==0:
            success_times.append(event_time(e.get('created_at')))
    latest_success_at=max(success_times+[datetime.min.replace(tzinfo=timezone.utc)])
    if latest_success_at>event_time(latest_error_at):latest_error=None
    latest_failed=next((c for c in reversed(calls) if c['state']=='failed'),None)
    retry_count=sum(c['state']=='failed' and latest_failed and c['input_hash']==latest_failed['input_hash'] for c in calls)
    visual_count=sum(bool(a['visual']) for a in assets)
    published_memory=[r for r in t.get('content_memory',[]) if decode(r['data']).get('kind')!='production_quality']
    stages=[('Discover','项目发现','completed' if projects else 'empty'),('Analyze','视觉理解','completed' if visual_count>=9 else 'pending'),('Rank','候选比较','evidence' if selected else 'pending'),('Select','选图与排序','completed' if previews else 'pending'),('Compose','双平台组稿','blocked' if latest_error and not previews else ('completed' if previews else 'pending')),('Review','独立审核','completed' if last_report.get('decision',{}).get('independent_review',{}).get('approved') else 'pending'),('Publish','真实发布','locked'),('Learn','效果学习','empty' if not published_memory else 'evidence')]
    journal=[]
    allowed={'nine_image_real_ai_result','nine_image_inventory_and_review','bounded_transient_resume','preliminary_visual_exclusion','bounded_visual_working_set','pause_changed','templates_composed','backup_verified','control_center_action','url_project_imported','qualified_assets_persisted','weekly_supply_started','weekly_plan_created','weekly_slot_updated','weekly_plan_checkpoint','weekly_primary_swapped','weekly_supply_insufficient'}
    for e in reversed(events):
        if e['kind'] not in allowed:continue
        d=decode(e['data']);brief={k:d[k] for k in ('status','error','task','prior_attempts','reason','project_id','paused','basis','asset_ids','exclusions','action') if k in d}
        journal.append({'at':e['created_at'],'kind':e['kind'],'summary':brief,'id':e['id']})
    # Do not include full events or transport captures in any frontend endpoint.
    memory={k:[dict(r,data=decode(r['data'])) for r in t.get(k,[]) if r.get('environment')==('mock' if source=='mock' else 'production')] for k in ('content_memory','strategy_memory','experiments')}
    memory['production_quality']=[r for r in memory['content_memory'] if r['data'].get('kind')=='production_quality']
    memory['content_memory']=[r for r in memory['content_memory'] if r['data'].get('kind')!='production_quality']
    recent=max([e['created_at'] for e in events]+[c['at'] for c in calls]+[''])
    origin['as_of']=recent;origin['read_at']=datetime.now(timezone.utc).isoformat()
    config=cfg.get('config.json',{});ai=cfg.get('ai_config.json',{})
    local_now=datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8)))
    week_start=(local_now.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=local_now.weekday())).astimezone(timezone.utc).isoformat()
    active_calls=[c for c in calls if c.get('environment')==('mock' if source=='mock' else 'production')]
    week_calls=[c for c in active_calls if c.get('at','')>=week_start]
    def token_count(c):
        if c.get('total_tokens') is not None:return c['total_tokens']
        if c.get('input_tokens') is not None and c.get('output_tokens') is not None:return c['input_tokens']+c['output_tokens']
        return c.get('reserved_tokens') or 0
    def reported_sum(rows,key):
        values=[c[key] for c in rows if c.get(key) is not None]
        return sum(values) if values else None
    weekly_used=sum(token_count(c) for c in week_calls);weekly_cap=ai.get('weekly_tokens') or 0
    last_budget=next((decode(e['data']).get('ai_budget') for e in reversed(events) if e['kind']=='weekly_plan_checkpoint' and isinstance(decode(e['data']),dict) and decode(e['data']).get('ai_budget')),None)
    run_id=(last_budget or {}).get('run_id') or next((c.get('run_id') for c in reversed(active_calls) if c.get('run_id')),None)
    run_calls=[c for c in active_calls if run_id and c.get('run_id')==run_id]
    run_used=(last_budget or {}).get('run_token_delta',sum(token_count(c) for c in run_calls))
    token_budget={'budget_tokens':weekly_cap,'used_tokens':weekly_used,'remaining_tokens':max(0,weekly_cap-weekly_used),
        'usage_percent':round(weekly_used*100/weekly_cap,1) if weekly_cap else None,
        'input_tokens':reported_sum(week_calls,'input_tokens'),
        'output_tokens':reported_sum(week_calls,'output_tokens'),
        'cached_tokens':reported_sum(week_calls,'cached_tokens'),
        'reasoning_tokens':reported_sum(week_calls,'reasoning_tokens'),
        'weekly_token_delta':(last_budget or {}).get('weekly_token_delta',weekly_used),
        'current_run_id':run_id,'current_run_token_delta':run_used,
        'current_run_input_tokens':(last_budget or {}).get('run_input_tokens',reported_sum(run_calls,'input_tokens')),
        'current_run_output_tokens':(last_budget or {}).get('run_output_tokens',reported_sum(run_calls,'output_tokens')),
        'current_run_cached_tokens':(last_budget or {}).get('run_cached_tokens',reported_sum(run_calls,'cached_tokens')),
        'current_run_reasoning_tokens':(last_budget or {}).get('run_reasoning_tokens',reported_sum(run_calls,'reasoning_tokens')),
        'usd_actual':reported_sum(week_calls,'actual_cost'),
        'usd_estimated_or_reserved':reported_sum(week_calls,'usd_estimated_or_reserved'),
        'usd_unknown_calls':sum(c.get('cost') is None for c in week_calls),
        'emergency_usd_cap_per_run':ai.get('emergency_usd_cap',130)}
    model_names=sorted({c['model'] for c in calls})
    slot_updates={}
    for e in events:
        if e.get('kind')!='weekly_slot_updated':continue
        d=decode(e.get('data')) or {};key=(d.get('plan_id'),d.get('day'),d.get('role'));at=e.get('created_at')
        if key[0] and at and at>slot_updates.get(key,''):slot_updates[key]=at
    weekly=[];plan=next(iter(sorted(t.get('weekly_plans',[]),key=lambda x:(x['state'] in ('supplying','producing','recoverable'),x['week_start'],x['updated_at']),reverse=True)),None)
    if plan:
        recovery_states={}
        for e in events:
            d=decode(e.get('data')) or {};kind=e.get('kind')
            if kind not in ('weekly_slot_auto_recovery','weekly_slot_updated'):continue
            if d.get('plan_id')!=plan['id']:continue
            key=(d.get('plan_id'),d.get('day'),d.get('role'));at=e.get('created_at') or ''
            if not all(key) or at<recovery_states.get(key,('',None))[0]:continue
            state=d.get('state') if kind=='weekly_slot_auto_recovery' else ('completed' if d.get('auto_repaired') else 'none')
            recovery_states[key]=(at,state)
        plan=dict(plan)
        plan['auto_repaired_slots']=sum(state=='completed' for _,state in recovery_states.values())
        plan['auto_repairing_slots']=sum(state in ('retrying','replaced') for _,state in recovery_states.values())
        revision={(r['content_id'],r['platform']):decode(r['data']) for r in t.get('revisions',[])}
        review={(r['content_id'],r['platform']):decode(r['data']) for r in t.get('reviews',[])}
        names={p['id']:p['name'] for p in projects}
        for s in sorted((x for x in t.get('weekly_slots',[]) if x['plan_id']==plan['id']),key=lambda x:(x['day'],x['role'])):
            drafts={pl:revision.get((s.get('content_id'),pl)) for pl in ('douyin','xiaohongshu')}
            weekly.append(dict(s,updated_at=slot_updates.get((s['plan_id'],s['day'],s['role'])),project_name=names.get(s['project_id'],s['project_id']),drafts=drafts,
              reviews={pl:(review.get((s.get('content_id'),pl)) or {}).get('status') for pl in ('douyin','xiaohongshu')}))
    weekly_plan={'plan':dict(plan) if plan else None,'slots':weekly}
    candidate_count=sum(p['inventory_class']=='production_candidate_inventory' for p in projects)
    cleared_count=sum(p['publishable'] for p in projects)
    current_success=latest_success_at>datetime.min.replace(tzinfo=timezone.utc)
    output={'origin':origin,'source':source,'status':'Paused' if settings.get('paused') else ('Degraded' if latest_error else ('Healthy' if current_success else 'Online')),'provider_status':'Degraded' if latest_error else ('Healthy' if current_success else 'Unknown'),'error':latest_error,'retry_count':retry_count if latest_error else 0,'recoverable':bool(latest_error and retry_count<3),'paused':bool(settings.get('paused')),'projects':projects,'inventory':{'production_candidate_inventory':candidate_count,'publish_cleared_inventory':cleared_count,'qualified_projects':candidate_count},'selected_project':selected['id'] if selected else None,'content_id':cid,'stages':[{'name':n,'label':l,'state':s} for n,l,s in stages],'previews':previews,'gate':gate,'weekly_plan':weekly_plan,'calls':calls,'token_budget':token_budget,'journal':journal[:60],'memory':memory,'history':[dict(r,data=decode(r['data'])) for r in t.get('history',[])],'queue':t.get('queue',[]),'snapshots':[r for r in t.get('snapshots',[]) if decode(r.get('data',{})).get('source')==('mock' if source=='mock' else 'official')],'models':model_names,'limits':{k:ai.get(k) for k in ('per_call_token_caps','per_slot_tokens','per_run_tokens','daily_tokens','weekly_tokens','per_run_call_limit','per_hour_call_limit','per_day_call_limit','per_slot_call_limit','weekly_call_limit','emergency_usd_cap','timeout_seconds','maximum_attempts')},'controls':{'ai_enabled':config.get('ai_enabled',False),'discovery_enabled':config.get('public_collection',{}).get('enabled',False),'publishing_disabled':config.get('publishing_disabled',True),'autonomy':config.get('autonomy'),'local_only':True},'notices':[{'id':n['id'],'message':n['message'],'severity':n['severity']} for n in t.get('notices',[]) if not n.get('ack_at')],'runner':{'leases':t.get('leases',[]),'last_runs':t.get('runtime_runs',[])[-3:],'online_verified':False},'backups':[{'at':e['created_at'],'kind':e['kind']} for e in events if e['kind'] in ('backup_verified','restored_paused')][-5:]}
    output['binding']=hashlib.sha256(json.dumps([source,settings.get('paused'),config],sort_keys=True).encode()).hexdigest()
    return clean(output),image_map

def action(root,source,name,binding):
    if source not in ('local','mock') or name not in ('pause','resume'):raise ValueError('仅支持本地环境暂停／恢复；云端、发布、预算及真实 AI 重试均不可在此执行')
    current,_=projection(root,source)
    if current['binding']!=binding:raise ValueError('状态已变化，请刷新后重试')
    from pipeline import Runtime
    app=Runtime(root if source=='local' else root/'sandbox')
    try:
        app.pause(name=='pause')
        with app.db:app.event('control_center_action',{'action':name,'actor':'LOCAL_OPERATOR','scope':source,'executes_ai':False})
    finally:app.close()
    return {'ok':True,'message':'已更新本地暂停状态；未执行 tick、AI 或发布。'}

def make_server(root=ROOT,port=8770):
    root=Path(root).resolve();csrf=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def reply(self,code,body,kind='application/json; charset=utf-8'):
            if not isinstance(body,bytes):body=(json.dumps(body,ensure_ascii=False) if not isinstance(body,str) else body).encode()
            self.send_response(code);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'");self.end_headers();self.wfile.write(body)
        def valid(self):return self.headers.get('Host')==f'127.0.0.1:{self.server.server_port}'
        def do_GET(self):
            if not self.valid():return self.reply(403,{'error':'Host rejected'})
            u=urlparse(self.path);q=parse_qs(u.query);source=q.get('source',['cloud'])[0]
            try:
                if u.path=='/api/state':
                    data,_=projection(root,source);data['csrf']=csrf;return self.reply(200,data)
                if u.path=='/asset':
                    _,images=projection(root,source);p=images.get(q.get('id',[''])[0])
                    if not p:return self.reply(404,{'error':'原图暂不可用'})
                    return self.reply(200,p.read_bytes(),mimetypes.guess_type(p)[0] or 'application/octet-stream')
                files={'/':'index.html','/app.js':'app.js','/style.css':'style.css'}
                if u.path not in files:return self.reply(404,{'error':'Not found'})
                p=root/'control_center'/files[u.path];return self.reply(200,p.read_bytes(),{'html':'text/html; charset=utf-8','js':'text/javascript; charset=utf-8','css':'text/css; charset=utf-8'}[p.suffix[1:]])
            except (ValueError,FileNotFoundError,KeyError,sqlite3.Error):self.reply(409,{'error':'数据源暂不可用或完整性校验未通过，请检查来源后重试。'})
        def do_POST(self):
            expected=f'http://127.0.0.1:{self.server.server_port}'
            if not self.valid() or self.headers.get('Origin')!=expected or self.path!='/api/control':return self.reply(403,{'error':'Origin rejected'})
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 0<n<=8192:return self.reply(413,{'error':'Invalid size'})
                d=json.loads(self.rfile.read(n))
                if not secrets.compare_digest(str(d.get('csrf','')),csrf):return self.reply(403,{'error':'CSRF rejected'})
                if d.get('confirmed') is not True:return self.reply(400,{'error':'需要明确确认'})
                return self.reply(200,action(root,d.get('source'),d.get('action'),d.get('binding')))
            except (ValueError,TypeError,KeyError):return self.reply(409,{'error':'操作未执行：状态变化或操作不在允许范围。'})
        def log_message(self,*args):pass
    return ThreadingHTTPServer(('127.0.0.1',port),Handler)

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--port',type=int,default=8770);a=p.parse_args()
    server=make_server(port=a.port);print(f'Control Center http://127.0.0.1:{a.port}',flush=True);server.serve_forever()
