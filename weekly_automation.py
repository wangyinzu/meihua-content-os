"""Resumable 7-day, primary-plus-backup production orchestration."""
import argparse,json,os,re,sqlite3,subprocess,uuid
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from content_os import digest,dump,utcnow
from fixtures import init_mock
from live_ai_dry_run import PreparationRuntime
from persistence import GitHubBranchStore,export_state
from public_assets import collect as discover,PublicClient,checkpoint_path
from durable_assets import GitHubReleaseStore,sync_qualified
from architecture_source_registry import active_source_urls
from six_project_production import durable_candidates,project_identity,produced_project_identity_keys,transfer,produce

TZ=ZoneInfo('Asia/Shanghai')
TERMINAL=('needs_approval','ready_to_publish','rights_pending','production_complete')
SUPPLY_WEEKDAY=3  # Thursday, datetime.weekday()
PRODUCTION_WEEKDAYS={4,5,6}  # Friday through Sunday
TOKEN_BUDGET_VERSION=2
MAX_CANDIDATE_ATTEMPTS=2
MAX_CANDIDATE_REPLACEMENTS=2
TRANSIENT_PROVIDER_ERRORS={'TimeoutError','URLError','http_408','http_429','http_502','http_503','http_504','upstream_error','transient_resume_attempts_exhausted'}
HARD_BLOCKER_PREFIXES=('cloud_','outside_run_window','rate_limit_','call_limit_','daily_call_','weekly_call_','token_budget_',
                       'emergency_usd_cap','pending_ai_','invalid_ai_','invalid_limit','invalid_budget','invalid_https_',
                       'task_not_allowlisted','unknown_model_tier','invalid_override','manual_override','reasoning_',
                       'upgrade_reason','visual_token_bound','unrecognized_input_block','input_token_limit',
                       'pricing_','billing_','invalid_price','returned_usage_exceeds_token_guard',
                       'prior_call_failed_or_unknown','required_cached_result_missing_or_changed',
                       'shared_visual_package_mismatch','secret_echo_rejected','redirect_rejected','http_400','http_401',
                       'http_403','http_404','http_422','provider_hard_quota:','provider_retry_wait_limit')

def authorize_budget(root):
    path=Path(root)/'live_ai'/'ai_config.json';config=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    from ai_guardrails import EMERGENCY_USD_CAP
    if config.get('token_budget_version')!=TOKEN_BUDGET_VERSION:
        from ai_guardrails import derive_token_budgets
        dbpath=Path(root)/'live_ai'/'content.sqlite';calls=[]
        if dbpath.exists():
            db=sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
            try:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_calls'").fetchone():
                    cols={r['name'] for r in db.execute('PRAGMA table_info(ai_calls)')}
                    fields=[x for x in ('task','reserved_tokens') if x in cols]
                    if len(fields)==2:
                        usage_fields=[x for x in ('total_tokens','input_tokens','output_tokens') if x in cols]
                        fields.extend(usage_fields)
                        calls=[dict(r) for r in db.execute('SELECT '+','.join(fields)+" FROM ai_calls WHERE environment='production'")]
            finally:db.close()
        config.update(derive_token_budgets(calls));config['token_budget_version']=TOKEN_BUDGET_VERSION
        legacy={k:config.get(k) for k in ('daily_cost','weekly_cost','dry_run_total_cost') if config.get(k) is not None}
        if legacy:config.setdefault('legacy_usd_budget',legacy)
        config.update(daily_cost=None,weekly_cost=None,dry_run_total_cost=None,usd_budget_mode='emergency_per_run')
        config['emergency_usd_cap']=EMERGENCY_USD_CAP
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text(dump(config),encoding='utf-8')
    if config.get('emergency_usd_cap')!=EMERGENCY_USD_CAP:
        config['emergency_usd_cap']=EMERGENCY_USD_CAP;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(dump(config),encoding='utf-8')
    return {k:config[k] for k in ('per_call_token_caps','per_slot_tokens','per_run_tokens','daily_tokens','weekly_tokens','per_run_call_limit','per_hour_call_limit','per_day_call_limit','per_slot_call_limit','weekly_call_limit','emergency_usd_cap')}

def budget_snapshot(app,now,run_id):
    from ai_guardrails import SHANGHAI
    week_start=(now.astimezone(SHANGHAI).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=now.astimezone(SHANGHAI).weekday())).astimezone(timezone.utc).isoformat()
    run=app.db.execute('''SELECT COALESCE(SUM(COALESCE(c.total_tokens,c.input_tokens+c.output_tokens,c.reserved_tokens)),0),COUNT(*),COALESCE(SUM(COALESCE(c.cost,c.budget_cost,c.reserved_cost,0)),0),SUM(CASE WHEN d.cost_source='provider_reported_usd' THEN c.cost END),SUM(c.input_tokens),SUM(c.output_tokens),SUM(c.cached_tokens) FROM ai_calls c LEFT JOIN ai_call_details d ON d.call_id=c.id WHERE c.environment=? AND c.run_id=?''',(app.environment,run_id)).fetchone()
    week=app.db.execute('''SELECT COALESCE(SUM(COALESCE(c.total_tokens,c.input_tokens+c.output_tokens,c.reserved_tokens)),0),COUNT(*),COALESCE(SUM(COALESCE(c.cost,c.budget_cost,c.reserved_cost,0)),0),SUM(CASE WHEN d.cost_source='provider_reported_usd' THEN c.cost END),SUM(c.input_tokens),SUM(c.output_tokens),SUM(c.cached_tokens) FROM ai_calls c LEFT JOIN ai_call_details d ON d.call_id=c.id WHERE c.environment=? AND c.at>=?''',(app.environment,week_start)).fetchone()
    reasoning=app.db.execute('SELECT SUM(d.reasoning_tokens) FROM ai_call_details d JOIN ai_calls c ON c.id=d.call_id WHERE c.environment=? AND c.at>=?',(app.environment,week_start)).fetchone()[0]
    run_reasoning=app.db.execute('SELECT SUM(d.reasoning_tokens) FROM ai_call_details d JOIN ai_calls c ON c.id=d.call_id WHERE c.environment=? AND c.run_id=?',(app.environment,run_id)).fetchone()[0]
    cfg=json.loads((app.root/'ai_config.json').read_text(encoding='utf-8')) if (app.root/'ai_config.json').exists() else {}
    run_delta=max(0,run[0]-getattr(app,'weekly_ai_tokens_at_start',0))
    return {'run_id':run_id,'run_token_delta':run_delta,'run_calls':max(0,run[1]-getattr(app,'weekly_ai_calls_at_start',0)),'run_input_tokens':run[4],
            'run_output_tokens':run[5],'run_cached_tokens':run[6],'run_reasoning_tokens':run_reasoning,
            'weekly_token_delta':week[0],
            'weekly_calls':week[1],'weekly_input_tokens':week[4],'weekly_output_tokens':week[5],
            'weekly_cached_tokens':week[6],'weekly_reasoning_tokens':reasoning,
            'run_usd_actual':run[3],'run_usd_estimated_or_reserved':run[2],
            'weekly_usd_actual':week[3],'weekly_usd_estimated_or_reserved':week[2],
            'run_tokens_limit':cfg.get('per_run_tokens'),'weekly_tokens_limit':cfg.get('weekly_tokens'),
            'emergency_usd_cap':cfg.get('emergency_usd_cap',130),'publishing_disabled':True}

def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS weekly_plans(
      id TEXT PRIMARY KEY,week_start TEXT NOT NULL,timezone TEXT NOT NULL,state TEXT NOT NULL,
      expected INTEGER NOT NULL,completed INTEGER NOT NULL DEFAULT 0,failed INTEGER NOT NULL DEFAULT 0,
      started_at TEXT NOT NULL,updated_at TEXT NOT NULL,error TEXT);
    CREATE TABLE IF NOT EXISTS weekly_slots(
      plan_id TEXT NOT NULL REFERENCES weekly_plans(id),day TEXT NOT NULL,
      role TEXT NOT NULL CHECK(role IN ('primary','backup')),content_id TEXT,
      project_id TEXT NOT NULL,status TEXT NOT NULL,ordinal INTEGER NOT NULL,reused INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(plan_id,day,role),UNIQUE(plan_id,project_id));
    CREATE TABLE IF NOT EXISTS weekly_slot_failures(
      plan_id TEXT NOT NULL,day TEXT NOT NULL,role TEXT NOT NULL,project_id TEXT NOT NULL,
      stage TEXT NOT NULL,exception_type TEXT NOT NULL,message TEXT NOT NULL,
      last_successful_stage TEXT,updated_at TEXT NOT NULL,
      candidate_attempts INTEGER NOT NULL DEFAULT 0,replacement_count INTEGER NOT NULL DEFAULT 0,
      excluded_project_ids TEXT NOT NULL DEFAULT '[]',attempt_run_id TEXT,PRIMARY KEY(plan_id,day,role));
    CREATE TABLE IF NOT EXISTS manual_weekly_batches(
      plan_id TEXT PRIMARY KEY REFERENCES weekly_plans(id),request_id TEXT NOT NULL UNIQUE);
    ''')
    if 'reused' not in {r['name'] for r in app.db.execute('PRAGMA table_info(weekly_slots)')}:
        app.db.execute('ALTER TABLE weekly_slots ADD COLUMN reused INTEGER NOT NULL DEFAULT 0')
    failure_columns={r['name'] for r in app.db.execute('PRAGMA table_info(weekly_slot_failures)')}
    for name,definition in (('candidate_attempts','INTEGER NOT NULL DEFAULT 0'),
                            ('replacement_count','INTEGER NOT NULL DEFAULT 0'),
                            ('excluded_project_ids',"TEXT NOT NULL DEFAULT '[]'"),('attempt_run_id','TEXT')):
        if name not in failure_columns:app.db.execute(f'ALTER TABLE weekly_slot_failures ADD COLUMN {name} {definition}')

def failure_message(exc):
    message=' '.join(str(exc).split())[:500]
    message=re.sub(r'(?i)bearer\s+\S+','Bearer [redacted]',message)
    return re.sub(r'(?i)(api[_-]?key|authorization|token|secret|password)(\s*[:=]\s*)[^,\s]+',r'\1\2[redacted]',message)

def next_monday(now):
    local=now.astimezone(TZ).date()
    return local+timedelta(days=(7-local.weekday())%7 or 7)

def active(app):
    return app.db.execute("""SELECT p.* FROM weekly_plans p
      WHERE p.state IN ('supplying','producing','recoverable')
      AND NOT EXISTS(SELECT 1 FROM manual_weekly_batches m WHERE m.plan_id=p.id)
      ORDER BY p.week_start DESC LIMIT 1""").fetchone()

def create_plan(app,project_ids,now,plan_id=None):
    if plan_id:
        row=app.db.execute('SELECT week_start FROM weekly_plans WHERE id=?',(plan_id,)).fetchone()
        if not row:raise ValueError('weekly_plan_missing')
        start=date.fromisoformat(row['week_start']);ident=plan_id
    else:start=next_monday(now);ident='week-'+start.isoformat()
    produced=produced_project_identity_keys(app);project_rows={p['id']:p for p in app.rows('projects')};selected=[];seen=set()
    for pid in project_ids:
        keys=project_identity(project_rows[pid]) if pid in project_rows else {'project:'+pid}
        if keys & (produced|seen):continue
        selected.append(pid);seen.update(keys)
        if len(selected)==14:break
    if len(selected)<14:raise ValueError(f'insufficient_unique_inventory:{len(selected)}/14')
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO weekly_plans VALUES(?,?,?,"producing",14,0,0,?,?,NULL)',(ident,start.isoformat(),'Asia/Shanghai',utcnow(),utcnow()))
        app.db.execute('UPDATE weekly_plans SET state="producing",updated_at=?,error=NULL WHERE id=?',(utcnow(),ident))
        for i,pid in enumerate(selected):
            primary=i<7;day=(start+timedelta(days=i if primary else i-7)).isoformat();role='primary' if primary else 'backup'
            app.db.execute('INSERT OR IGNORE INTO weekly_slots(plan_id,day,role,content_id,project_id,status,ordinal) VALUES(?,?,?,?,?,?,?)',(ident,day,role,None,pid,'pending',i))
        app.event('weekly_plan_created',{'plan_id':ident,'week_start':start.isoformat(),'slots':14,'timezone':'Asia/Shanghai'})
    return ident

def replenish_unique_candidates(public,app,now,diagnostics=None,required_count=14,client=None):
    collection=public.config.get('public_collection',{})
    collection.update(enabled=True,sources=active_source_urls(),projects_per_run=4,pages_per_source=12,
                      max_inventory_projects=120,daily_download_mb=2048)
    public.config['public_collection']=collection
    public.config_path.write_text(json.dumps(public.config,ensure_ascii=False),encoding='utf-8')
    if type(required_count) is not int or required_count<1:raise ValueError('invalid_unique_candidate_target')
    client=client or PublicClient(min(2048,collection['daily_download_mb'])*1024**2)
    qualified=durable_candidates(public,history_app=app,now=now)
    from learning import production_context
    production_memory=production_context(app)
    store=None;synced=set();rounds=0;result_statuses={};image_rejections={};asset_rejections={};candidate_rejections={};skip_reasons={};round_details=[];stop_reason=None
    while len(qualified)<required_count and len(public.rows('projects'))<min(120,collection.get('max_inventory_projects',30)) \
            and client.requests<client.MAX_REQUESTS and client.bytes<client.budget:
        checkpoint_pathname=checkpoint_path(public)
        checkpoint_before=json.loads(checkpoint_pathname.read_text(encoding='utf-8')) if checkpoint_pathname.exists() else {}
        report=discover(public,client=client,force=False,production_memory=production_memory)
        rounds+=1
        round_statuses={};round_rejections={};round_assets={};round_candidate_rejections={};round_skips={}
        for result in report.get('results',[]):
            status=result.get('candidate_state') or result.get('status','unknown')
            result_statuses[status]=result_statuses.get(status,0)+1
            round_statuses[status]=round_statuses.get(status,0)+1
            if result.get('status')=='skipped':
                reason=result.get('reason','unknown')
                skip_reasons[reason]=skip_reasons.get(reason,0)+1
                round_skips[reason]=round_skips.get(reason,0)+1
            if result.get('candidate_state')=='rejected_insufficient_images':
                check=result.get('image_check') or {}
                reason=(result.get('reason') or
                        f"effective_image_count_{check.get('effective_count',result.get('discovered_images',0))}_below_9")
                candidate_rejections[reason]=candidate_rejections.get(reason,0)+1
                round_candidate_rejections[reason]=round_candidate_rejections.get(reason,0)+1
            elif result.get('reason') and result.get('status') not in ('imported','skipped'):
                reason=result['reason']
                candidate_rejections[reason]=candidate_rejections.get(reason,0)+1
                round_candidate_rejections[reason]=round_candidate_rejections.get(reason,0)+1
            for reason,count in result.get('asset_rejections',{}).items():
                asset_rejections[reason]=asset_rejections.get(reason,0)+count
                round_assets[reason]=round_assets.get(reason,0)+count
            for error in result.get('download_errors',[]):
                reason='download_'+error.get('reason','unknown')
                asset_rejections[reason]=asset_rejections.get(reason,0)+1
                round_assets[reason]=round_assets.get(reason,0)+1
            for rejected in result.get('image_check',{}).get('rejected',[]):
                reason=rejected.get('reason','unknown')
                image_rejections[reason]=image_rejections.get(reason,0)+1
                round_rejections[reason]=round_rejections.get(reason,0)+1
        candidate_ids=set(report.get('inventory',{}).get('candidate_project_ids',[]))
        new_ids=candidate_ids-synced
        if new_ids:
            store=store or GitHubReleaseStore()
            sync_qualified(public,store,new_ids);synced.update(new_ids)
        updated=durable_candidates(public,history_app=app,now=now)
        checkpoint=json.loads(checkpoint_pathname.read_text(encoding='utf-8')) if checkpoint_pathname.exists() else {}
        round_details.append({'round':rounds,'project_urls_found':report.get('new_candidate_urls',0),
                              'source_pages_scanned':report.get('source_pages_scanned',0),
                              'source_pages_pending':report.get('source_pages_pending',0),
                              'candidates_attempted':report.get('new_candidates_attempted',0),
                              'unique_eligible':len(updated),'statuses':round_statuses,
                              'image_rejections':round_rejections,'candidate_rejections':round_candidate_rejections,
                              'asset_rejections':round_assets,'skipped_reasons':round_skips,
                              'sources':report.get('source_stats',{})})
        if len(updated)>=required_count:
            qualified=updated;stop_reason='target_reached';break
        new_processed=set(checkpoint.get('processed',[]))-set(checkpoint_before.get('processed',[]))
        if report.get('status')=='inventory_limit':
            qualified=updated;stop_reason='inventory_safety_limit';break
        if not any(checkpoint.get('pending',{}).values()) and not report.get('source_pages_pending') \
                and not new_processed and len(updated)<=len(qualified):
            qualified=updated;stop_reason='sources_exhausted';break
        qualified=updated
    if stop_reason is None:
        stop_reason=('target_reached' if len(qualified)>=required_count else 'project_inventory_safety_limit'
                     if len(public.rows('projects'))>=min(120,collection.get('max_inventory_projects',30))
                     else 'request_safety_limit' if client.requests>=client.MAX_REQUESTS
                     else 'download_safety_limit' if client.bytes>=client.budget else 'sources_exhausted')
    if diagnostics is not None:
        diagnostics.update(rounds=rounds,qualified=len(qualified),required=required_count,missing=max(0,required_count-len(qualified)),
                           stop_reason=stop_reason,round_details=round_details,result_statuses=result_statuses,
                           candidate_rejections=candidate_rejections,image_rejections=image_rejections,
                           asset_rejections=asset_rejections,
                           skipped_reasons=skip_reasons,
                           requests=client.requests,download_bytes=client.bytes)
    return qualified

def create_manual_batch(root,request_id,week_start):
    if not re.fullmatch(r'[a-f0-9-]{16,80}',request_id or ''):raise ValueError('invalid_manual_batch_request')
    try:start=date.fromisoformat(week_start)
    except (TypeError,ValueError):raise ValueError('invalid_manual_batch_week_start') from None
    if start.weekday()!=0:raise ValueError('manual_batch_must_start_monday')
    root=Path(root);app=PreparationRuntime(root/'live_ai')
    try:
        schema(app)
        prior=app.db.execute('''SELECT p.id AS plan_id,p.state,p.week_start,
                                (SELECT COUNT(*) FROM weekly_slots s WHERE s.plan_id=p.id) AS slot_count
                                FROM manual_weekly_batches m JOIN weekly_plans p ON p.id=m.plan_id
                                WHERE m.request_id=?''',(request_id,)).fetchone()
        if prior and prior['week_start']!=week_start:raise ValueError('manual_batch_request_scope_mismatch')
        if prior and (prior['state']!='insufficient_unique_inventory' or prior['slot_count']):
            return {'state':'already_created','plan_id':prior['plan_id'],'week_start':week_start}
        now=datetime.now(timezone.utc)
        projects=durable_candidates(app,history_app=app,now=now);discovery={}
        if len(projects)<14:
            public=init_mock(root/'public_test',base=Path(__file__).parent,count=0)
            try:
                existing_candidates=set(projects)
                discovered=replenish_unique_candidates(public,app,now,discovery)
                project_rows={p['id']:p for p in app.rows('projects')}
                for p in public.rows('projects'):project_rows.setdefault(p['id'],p)
                selected=[];seen=set()
                for pid in projects+discovered:
                    keys=project_identity(project_rows[pid]) if pid in project_rows else {'project:'+pid}
                    if keys&seen:continue
                    seen.update(keys);selected.append(pid)
                projects=selected
                if len(projects)>=14:
                    for pid in projects[:14]:
                        if pid not in existing_candidates:transfer(public,app,pid)
                    projects=durable_candidates(app,history_app=app,now=now)
            finally:public.close()
        ident=prior['plan_id'] if prior else f'week-{week_start}-batch-{digest(request_id)[:12]}'
        with app.db:
            state='producing' if len(projects)>=14 else 'insufficient_unique_inventory'
            missing=max(0,14-len(projects))
            error=None if state=='producing' else f'{len(projects)} unique projects available; 14 required; missing {missing}'
            if prior:
                app.db.execute('UPDATE weekly_plans SET state=?,completed=0,failed=0,updated_at=?,error=? WHERE id=?',
                               (state,utcnow(),error,ident))
            else:
                app.db.execute('INSERT INTO weekly_plans VALUES(?,?,?,?,14,0,0,?,?,?)',
                               (ident,start.isoformat(),'Asia/Shanghai',state,utcnow(),utcnow(),error))
                app.db.execute('INSERT INTO manual_weekly_batches VALUES(?,?)',(ident,request_id))
            if state=='producing':
                for i,pid in enumerate(projects[:14]):
                    day=(start+timedelta(days=i if i<7 else i-7)).isoformat()
                    app.db.execute('INSERT INTO weekly_slots(plan_id,day,role,content_id,project_id,status,ordinal) VALUES(?,?,?,?,?,?,?)',
                                   (ident,day,'primary' if i<7 else 'backup',None,pid,'pending',i))
            app.event('weekly_plan_created' if state=='producing' else 'weekly_batch_blocked',{'plan_id':ident,'week_start':week_start,'slots':14 if state=='producing' else 0,
                                             'timezone':'Asia/Shanghai','batch_type':'manual',
                                             'state':state,
                                             'unique_candidates':len(projects),'missing_unique_projects':missing})
        return {'state':state,'plan_id':ident,'week_start':week_start,'qualified':len(projects),
                'unique_candidates':len(projects),'missing':missing,'slots':14 if state=='producing' else 0,
                'discovery':discovery}
    finally:app.close()

def create_supply_checkpoint(app,now):
    start=next_monday(now);ident='week-'+start.isoformat()
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO weekly_plans VALUES(?,?,?,"supplying",14,0,0,?,?,NULL)',(ident,start.isoformat(),'Asia/Shanghai',utcnow(),utcnow()))
        app.db.execute('UPDATE weekly_plans SET state="supplying",updated_at=?,error=NULL WHERE id=?',(utcnow(),ident))
        app.event('weekly_supply_started',{'plan_id':ident,'week_start':start.isoformat(),'required':14,'timezone':'Asia/Shanghai'})
    return ident

def supply(root,now=None,force=False,inventory_only=False):
    now=now or datetime.now(timezone.utc);root=Path(root)
    public=init_mock(root/'public_test',base=root,count=0);app=PreparationRuntime(root/'live_ai')
    try:
        schema(app);current=active(app)
        if not current and not inventory_only:
            current=app.db.execute('''SELECT p.* FROM weekly_plans p WHERE p.state='insufficient_unique_inventory'
                AND NOT EXISTS(SELECT 1 FROM manual_weekly_batches m WHERE m.plan_id=p.id)
                AND NOT EXISTS(SELECT 1 FROM weekly_slots s WHERE s.plan_id=p.id)
                ORDER BY p.week_start DESC LIMIT 1''').fetchone()
        if current and current['state'] not in ('supplying','insufficient_unique_inventory'):
            return {'state':current['state'],'plan_id':current['id'],'reused':True}
        if not current:
            if not force and now.astimezone(TZ).weekday()!=SUPPLY_WEEKDAY:return {'state':'not_due'}
            if not inventory_only:create_supply_checkpoint(app,now)
        elif current['state']=='insufficient_unique_inventory':
            with app.db:
                app.db.execute('UPDATE weekly_plans SET state="supplying",updated_at=?,error=NULL WHERE id=?',(utcnow(),current['id']))
                app.event('weekly_supply_resumed',{'plan_id':current['id'],'week_start':current['week_start']})
        discovery={};qualified=replenish_unique_candidates(public,app,now,discovery)
        if len(qualified)<14:
            ident=current['id'] if current else 'week-'+next_monday(now).isoformat()
            with app.db:
                missing=max(0,14-len(qualified));error=f'{len(qualified)} unique projects available; 14 required; missing {missing}'
                app.db.execute('UPDATE weekly_plans SET state="insufficient_unique_inventory",updated_at=?,error=? WHERE id=?',(utcnow(),error,ident))
                app.event('weekly_supply_insufficient',{'plan_id':ident,'state':'insufficient_unique_inventory','unique_candidates':len(qualified),'required':14,'missing':missing,'discovery':discovery})
            return {'state':'insufficient_unique_inventory','unique_candidates':len(qualified),'required':14,'missing':missing,'error':error,'discovery':discovery}
        if inventory_only:
            if current:
                with app.db:app.db.execute('UPDATE weekly_plans SET state="supply_complete",updated_at=?,error=NULL WHERE id=?',(utcnow(),current['id']))
            return {'state':'supply_complete','qualified':len(qualified)}
        for pid in qualified[:14]:transfer(public,app,pid)
        ident=create_plan(app,qualified[:14],now,current['id'] if current else None)
        return {'state':'producing','plan_id':ident,'qualified':len(qualified)}
    finally:
        public.close();app.close()

def refresh(app,plan_id,error=None):
    rows=app.db.execute('SELECT status FROM weekly_slots WHERE plan_id=?',(plan_id,)).fetchall()
    complete=sum(r['status'] in TERMINAL for r in rows);failed=sum(r['status'] in ('recoverable','failed') for r in rows)
    state='production_complete' if complete==14 else 'recoverable' if failed else 'producing'
    app.db.execute('UPDATE weekly_plans SET state=?,completed=?,failed=?,updated_at=?,error=? WHERE id=?',(state,complete,failed,utcnow(),error,plan_id))
    return state,complete,failed

def notify_projection():
    """Refresh the read model after a durable project checkpoint."""
    if os.environ.get('GITHUB_ACTIONS')!='true':return
    subprocess.run(['gh','workflow','run','control-center-projection.yml','--ref','main'],
                   capture_output=True,text=True,timeout=30,check=False)

def transient_failure(failure):
    return failure['exception_type'] in ('TimeoutError','URLError') or failure['message'] in TRANSIENT_PROVIDER_ERRORS

def hard_blocker(failure):
    message=failure['message'].lower()
    return (failure['exception_type'] in ('GuardBlocked','AIBudgetExceeded') or
            message.startswith(HARD_BLOCKER_PREFIXES) or
            (message.startswith('http_') and not transient_failure(failure)))

def replacement_candidate(public,app,plan_id,slot,excluded,now,client):
    active_slots=app.db.execute('SELECT project_id FROM weekly_slots WHERE plan_id=? AND status NOT IN ('+
        ','.join('?' for _ in TERMINAL)+')',(plan_id,*TERMINAL)).fetchall()
    target=len(active_slots)+1
    diagnostics={}
    candidates=replenish_unique_candidates(public,app,now,diagnostics,required_count=target,client=client)
    live={p['id']:p for p in app.rows('projects')};found={p['id']:p for p in public.rows('projects')}
    used=set(excluded)|{slot['project_id']}|{r['project_id'] for r in app.db.execute('SELECT project_id FROM weekly_slots WHERE plan_id=? AND NOT(day=? AND role=?)',(plan_id,slot['day'],slot['role']))}
    used_keys=produced_project_identity_keys(app)
    for pid in used:
        project=live.get(pid) or found.get(pid)
        if project:used_keys.update(project_identity(project))
    for pid in candidates:
        if pid in used:continue
        project=found.get(pid) or live.get(pid)
        if not project or project_identity(project)&used_keys:continue
        if pid not in live:
            try:transfer(public,app,pid)
            except Exception as exc:
                with app.db:app.event('weekly_slot_replacement_rejected',{'plan_id':plan_id,'day':slot['day'],'role':slot['role'],'project_id':pid,'reason':failure_message(exc)})
                continue
        return pid,diagnostics
    return None,diagnostics

def run(root,now=None,producer=produce,persist=True,recovery=False,plan_id=None,slot_numbers=None,manual_run=False,content_recovery=False,continue_pending=False,preserve_projects=False):
    if recovery and manual_run:raise ValueError('recovery_and_manual_run_are_mutually_exclusive')
    if content_recovery and not recovery:raise ValueError('content_recovery_requires_existing_plan_recovery_mode')
    if continue_pending and (not recovery or content_recovery):raise ValueError('continue_pending_requires_slot_recovery')
    if recovery or manual_run:
        explicit=(os.environ.get('GITHUB_EVENT_NAME')=='workflow_dispatch' and os.environ.get('MEIHUA_MANUAL_RUN_ENABLED')=='true') or (os.environ.get('GITHUB_EVENT_NAME')=='repository_dispatch' and bool(os.environ.get('MEIHUA_OWNER_REQUEST_ID')))
        if os.environ.get('GITHUB_ACTIONS')=='true' and not explicit:
            raise ValueError('manual_run_requires_explicit_dispatch')
    now=now or datetime.now(timezone.utc);root=Path(root);app=PreparationRuntime(root/'live_ai');replacement_public=None
    try:
        from model_adapter import schema as ai_schema
        ai_schema(app);schema(app);app.ai_run_id=os.environ.get('GITHUB_RUN_ID') or f'weekly-{uuid.uuid4().hex}'
        app.weekly_ai_calls_at_start=app.db.execute('SELECT COUNT(*) FROM ai_calls WHERE environment=? AND run_id=?',(app.environment,app.ai_run_id)).fetchone()[0]
        app.weekly_ai_tokens_at_start=app.db.execute('SELECT COALESCE(SUM(COALESCE(total_tokens,input_tokens+output_tokens,reserved_tokens)),0) FROM ai_calls WHERE environment=? AND run_id=?',(app.environment,app.ai_run_id)).fetchone()[0];plan=active(app)
        if manual_run and plan_id:
            plan=app.db.execute('''SELECT p.* FROM weekly_plans p JOIN manual_weekly_batches m ON m.plan_id=p.id
                                   WHERE p.id=? AND p.state='producing' ''',(plan_id,)).fetchone()
            if not plan:raise ValueError('manual_batch_checkpoint_mismatch')
        elif recovery and plan_id:
            states=('recoverable','production_complete') if content_recovery else ('recoverable',)
            plan=app.db.execute('SELECT * FROM weekly_plans WHERE id=? AND state IN ('+','.join('?' for _ in states)+')',(plan_id,*states)).fetchone()
            if not plan:raise ValueError('recovery_checkpoint_mismatch')
        elif content_recovery:
            plan=app.db.execute('SELECT * FROM weekly_plans WHERE id=? AND state IN ("recoverable","production_complete")',(plan_id,)).fetchone()
            if not plan:raise ValueError('content_recovery_checkpoint_mismatch')
        if not plan:return {'state':'no_active_plan'}
        if recovery:
            if not content_recovery and (plan['id']!=plan_id or plan['state']!='recoverable'):raise ValueError('recovery_checkpoint_mismatch')
        if recovery or (manual_run and slot_numbers is not None):
            if not slot_numbers or len(slot_numbers)!=len(set(slot_numbers)) or any(type(n) is not int or n<1 or n>14 for n in slot_numbers):raise ValueError('invalid_recovery_slots' if recovery else 'invalid_manual_slots')
            slots=app.db.execute('SELECT * FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(plan['id'],)).fetchall()
            selected={n-1 for n in slot_numbers}
            by_ordinal={s['ordinal']:s for s in slots}
            allowed=('recoverable',*TERMINAL) if content_recovery else ('recoverable',) if recovery else ('pending',)
            if len(slots)!=14 or not selected.issubset(by_ordinal) or any(by_ordinal[n]['status'] not in allowed or (content_recovery and not by_ordinal[n]['content_id']) for n in selected):
                raise ValueError('recovery_slots_not_recoverable' if recovery else 'manual_slots_not_pending')
            if continue_pending:selected.update(s['ordinal'] for s in slots if s['status']=='pending')
        else:slots=app.db.execute('SELECT * FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(plan['id'],)).fetchall()
        results=[];auto_repaired_slots=0;blocked=None;deferred=[];replacement_client=None
        def persist_checkpoint():
            if persist:
                GitHubBranchStore().save(export_state(root));notify_projection()
        for slot in slots:
            if (recovery or (manual_run and slot_numbers is not None)) and slot['ordinal'] not in selected:continue
            if slot['status'] in TERMINAL and not content_recovery:continue
            state_row=app.db.execute('SELECT * FROM weekly_slot_failures WHERE plan_id=? AND day=? AND role=?',(plan['id'],slot['day'],slot['role'])).fetchone()
            candidate_attempts=state_row['candidate_attempts'] if state_row and state_row['project_id']==slot['project_id'] else 0
            replacement_count=state_row['replacement_count'] if state_row else 0
            try:excluded=json.loads(state_row['excluded_project_ids']) if state_row else []
            except (TypeError,ValueError):excluded=[]
            previous_failure=dict(state_row) if state_row else None
            if previous_failure and previous_failure['attempt_run_id']!=app.ai_run_id:
                candidate_attempts=0
            attempts_this_run=0;slot_repaired=False
            while True:
                if candidate_attempts>=MAX_CANDIDATE_ATTEMPTS:
                    if previous_failure and (transient_failure(previous_failure) or preserve_projects):
                        prefix='provider_recovery_attempts_exhausted:' if transient_failure(previous_failure) else 'existing_project_recovery_attempts_exhausted:'
                        reason=prefix+previous_failure['message']
                        deferred.append(reason)
                        with app.db:
                            app.event('weekly_slot_auto_recovery',{'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],
                                'state':'deferred','project_id':slot['project_id'],'reason':reason,'attempts':candidate_attempts,'run_id':app.ai_run_id})
                        results.append({'project_id':slot['project_id'],'status':'recoverable','reason':reason})
                        persist_checkpoint();break
                    elif replacement_count>=MAX_CANDIDATE_REPLACEMENTS:
                        blocked='automatic_candidate_replacements_exhausted'
                    else:
                        try:
                            if replacement_public is None:
                                replacement_public=init_mock(root/'public_test',base=Path(__file__).parent,count=0)
                                replacement_client=PublicClient(2048*1024**2)
                            replacement,discovery=replacement_candidate(replacement_public,app,plan['id'],slot,excluded,now,replacement_client)
                        except Exception as exc:
                            replacement=None;discovery={};blocked='candidate_refill_failed:'+failure_message(exc)
                        if not replacement:
                            blocked=blocked or 'insufficient_unique_replacement_inventory'
                        else:
                            failed_pid=slot['project_id'];excluded=list(dict.fromkeys([*excluded,failed_pid]))
                            replacement_count+=1;candidate_attempts=0;slot_repaired=True
                            with app.db:
                                app.db.execute('UPDATE weekly_slots SET project_id=?,content_id=NULL,status="recoverable" WHERE plan_id=? AND day=? AND role=?',(replacement,plan['id'],slot['day'],slot['role']))
                                app.db.execute('''INSERT INTO weekly_slot_failures
                                    (plan_id,day,role,project_id,stage,exception_type,message,last_successful_stage,updated_at,candidate_attempts,replacement_count,excluded_project_ids)
                                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(plan_id,day,role) DO UPDATE SET
                                    project_id=excluded.project_id,stage=excluded.stage,exception_type=excluded.exception_type,
                                    message=excluded.message,last_successful_stage=excluded.last_successful_stage,updated_at=excluded.updated_at,
                                    candidate_attempts=0,replacement_count=excluded.replacement_count,excluded_project_ids=excluded.excluded_project_ids''',
                                    (plan['id'],slot['day'],slot['role'],replacement,'candidate_replacement','CandidateReplaced',
                                     failure_message((previous_failure or {}).get('message') or 'candidate_attempts_exhausted'),
                                     (previous_failure or {}).get('last_successful_stage'),utcnow(),0,replacement_count,json.dumps(excluded)))
                                app.event('weekly_slot_auto_recovery',{'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],'state':'replaced',
                                    'failed_project_id':failed_pid,'replacement_project_id':replacement,'replacement_count':replacement_count,
                                    'discovery':discovery,'reason':(previous_failure or {}).get('message')})
                                refresh(app,plan['id'])
                            slot=dict(slot,project_id=replacement,content_id=None,status='recoverable');previous_failure=None
                            persist_checkpoint()
                            continue
                    if blocked:
                        failure=previous_failure or {'stage':'automatic_recovery','exception_type':'RecoveryBlocked','message':blocked,'last_successful_stage':None}
                        with app.db:
                            app.db.execute('UPDATE weekly_slots SET status="recoverable" WHERE plan_id=? AND day=? AND role=?',(plan['id'],slot['day'],slot['role']))
                            app.db.execute('''INSERT INTO weekly_slot_failures
                                (plan_id,day,role,project_id,stage,exception_type,message,last_successful_stage,updated_at,candidate_attempts,replacement_count,excluded_project_ids)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(plan_id,day,role) DO UPDATE SET
                                project_id=excluded.project_id,stage=excluded.stage,exception_type=excluded.exception_type,
                                message=excluded.message,last_successful_stage=excluded.last_successful_stage,updated_at=excluded.updated_at,
                                candidate_attempts=excluded.candidate_attempts,replacement_count=excluded.replacement_count,excluded_project_ids=excluded.excluded_project_ids''',
                                (plan['id'],slot['day'],slot['role'],slot['project_id'],failure['stage'],failure['exception_type'],
                                 failure['message'],failure.get('last_successful_stage'),utcnow(),candidate_attempts,replacement_count,json.dumps(excluded)))
                            refresh(app,plan['id'],blocked)
                            app.event('weekly_slot_auto_recovery',{'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],'state':'blocked',
                                'project_id':slot['project_id'],'reason':failure_message(blocked),'attempts':candidate_attempts,'replacement_count':replacement_count})
                        persist_checkpoint();break
                app.weekly_slot_context={'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],'project_id':slot['project_id'],'content_id':slot['content_id']}
                app.content_recovery_mode=content_recovery
                if os.environ.get('GITHUB_ACTIONS')=='true':
                    try:
                        from cloud_control_gate import admit
                        admit(ai=True,autonomous=True)
                    except RuntimeError as exc:
                        if str(exc) in ('cloud_autonomy_disabled','cloud_control_paused','cloud_ai_disabled'):
                            with app.db:
                                state,done,failed=refresh(app,plan['id'],str(exc))
                                app.event('weekly_plan_checkpoint',{'plan_id':plan['id'],'state':state,'completed':done,'failed':failed,'reason':str(exc),'publishing_disabled':True})
                            return {'plan_id':plan['id'],'state':'paused','completed':done,'failed':failed,'results':results,'reason':str(exc),'publishing_disabled':True}
                        raise
                failure=None
                try:r=producer(app,slot['project_id'],now,auto_approve=False,automated=not (recovery or manual_run))
                except Exception as exc:
                    progress=getattr(app,'production_progress',{})
                    failure={'stage':progress.get('stage','production'),'exception_type':getattr(exc,'cause_type',None) or type(exc).__name__,
                             'message':failure_message(exc),'last_successful_stage':progress.get('last_successful_stage')}
                    r={'project_id':slot['project_id'],'status':'recoverable','reason':failure['message']}
                status=r.get('status','recoverable') if isinstance(r,dict) else 'recoverable'
                if status not in TERMINAL:status='recoverable'
                if status=='recoverable' and failure is None:
                    progress=getattr(app,'production_progress',{})
                    failure={'stage':progress.get('stage','production_result'),'exception_type':'RecoverableResult',
                             'message':failure_message((r or {}).get('reason') or 'recoverable_result'),'last_successful_stage':progress.get('last_successful_stage')}
                if failure:
                    candidate_attempts+=1;attempts_this_run+=1;previous_failure=failure
                    if hard_blocker(failure):blocked=failure['message']
                    with app.db:
                        content_id=(r or {}).get('content_id') or slot['content_id']
                        app.db.execute('UPDATE weekly_slots SET content_id=?,status="recoverable" WHERE plan_id=? AND day=? AND role=?',(content_id,plan['id'],slot['day'],slot['role']))
                        app.db.execute('''INSERT INTO weekly_slot_failures
                            (plan_id,day,role,project_id,stage,exception_type,message,last_successful_stage,updated_at,candidate_attempts,replacement_count,excluded_project_ids)
                            VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(plan_id,day,role) DO UPDATE SET
                            project_id=excluded.project_id,stage=excluded.stage,exception_type=excluded.exception_type,
                            message=excluded.message,last_successful_stage=excluded.last_successful_stage,updated_at=excluded.updated_at,
                            candidate_attempts=excluded.candidate_attempts,replacement_count=excluded.replacement_count,excluded_project_ids=excluded.excluded_project_ids''',
                            (plan['id'],slot['day'],slot['role'],slot['project_id'],failure['stage'],failure['exception_type'],failure['message'],
                             failure['last_successful_stage'],utcnow(),candidate_attempts,replacement_count,json.dumps(excluded)))
                        app.db.execute('UPDATE weekly_slot_failures SET attempt_run_id=? WHERE plan_id=? AND day=? AND role=?',
                                       (app.ai_run_id,plan['id'],slot['day'],slot['role']))
                        refresh(app,plan['id'],failure['message'])
                        app.event('weekly_slot_auto_recovery',{'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],
                            'state':'blocked' if blocked else 'retrying','project_id':slot['project_id'],'attempts':candidate_attempts,
                            'replacement_count':replacement_count,'reason':failure['message']})
                    persist_checkpoint()
                    if not blocked:continue
                    break
                content_id=(r or {}).get('content_id') or slot['content_id']
                auto_repaired=bool(attempts_this_run or replacement_count or state_row)
                with app.db:
                    app.db.execute('UPDATE weekly_slots SET content_id=?,status=? WHERE plan_id=? AND day=? AND role=?',(content_id,status,plan['id'],slot['day'],slot['role']))
                    app.db.execute('DELETE FROM weekly_slot_failures WHERE plan_id=? AND day=? AND role=?',(plan['id'],slot['day'],slot['role']))
                    state,done,failed=refresh(app,plan['id'])
                    if auto_repaired:
                        auto_repaired_slots+=1
                        app.event('weekly_slot_auto_recovery',{'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],'state':'completed',
                            'project_id':slot['project_id'],'attempts':attempts_this_run,'replacement_count':replacement_count})
                    app.event('weekly_slot_updated',{'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],'project_id':slot['project_id'],
                        'content_id':content_id,'status':status,'failure':None,'content_recovery':content_recovery,'auto_repaired':auto_repaired})
                if attempts_this_run or replacement_count:r=dict(r,automatic_recovery={'attempts':attempts_this_run,'replacements':replacement_count})
                results.append(r);persist_checkpoint();break
            if blocked:
                results.append({'project_id':slot['project_id'],'status':'recoverable','reason':failure_message(blocked)})
                break
        state,done,failed=refresh(app,plan['id'])
        with app.db:app.event('weekly_plan_checkpoint',{'plan_id':plan['id'],'state':state,'completed':done,'failed':failed,'ai_budget':budget_snapshot(app,now,app.ai_run_id),'publishing_disabled':True})
        persist_checkpoint()
        if blocked or deferred:raise RuntimeError('weekly_auto_recovery_blocked:'+failure_message(blocked or deferred[0]))
        return {'plan_id':plan['id'],'state':state,'completed':done,'failed':failed,'results':results,
                'auto_repaired_slots':auto_repaired_slots,'publishing_disabled':True}
    finally:
        if replacement_public:replacement_public.close()
        app.close()

def swap(app,plan_id,day):
    schema(app);rows=app.db.execute('SELECT * FROM weekly_slots WHERE plan_id=? AND day=? ORDER BY role',(plan_id,day)).fetchall()
    if len(rows)!=2 or {r['role'] for r in rows}!={'primary','backup'}:raise ValueError('weekly_day_slots_missing')
    with app.db:
        temporary=day+'#swap'
        app.db.execute("UPDATE weekly_slots SET day=? WHERE plan_id=? AND day=? AND role='primary'",(temporary,plan_id,day))
        app.db.execute("UPDATE weekly_slots SET role='primary' WHERE plan_id=? AND day=? AND role='backup'",(plan_id,day))
        app.db.execute("UPDATE weekly_slots SET day=?,role='backup' WHERE plan_id=? AND day=?",(day,plan_id,temporary))
        app.event('weekly_primary_swapped',{'plan_id':plan_id,'day':day})

def execute(root,force=False,manual_run=False):
    root=Path(root);result=supply(root,force=force)
    if result.get('state')=='producing' or result.get('reused'):result=run(root,manual_run=manual_run)
    GitHubBranchStore().save(export_state(root));return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['supply','run','execute','create-manual-batch']);p.add_argument('--root',type=Path,default=Path('runtime'));p.add_argument('--force',action='store_true');p.add_argument('--inventory-only',action='store_true');p.add_argument('--recovery',action='store_true');p.add_argument('--content-recovery',action='store_true');p.add_argument('--manual-run',action='store_true');p.add_argument('--plan-id');p.add_argument('--slot-numbers');p.add_argument('--continue-pending',action='store_true');p.add_argument('--preserve-projects',action='store_true');p.add_argument('--request-id');p.add_argument('--week-start');a=p.parse_args()
    numbers=[int(x) for x in a.slot_numbers.split(',')] if a.slot_numbers else None
    if a.command=='create-manual-batch':
        if not a.request_id or not a.week_start:raise SystemExit('manual_batch_request_required')
        result=create_manual_batch(a.root,a.request_id,a.week_start)
        GitHubBranchStore().save(export_state(a.root))
    else:result=supply(a.root,force=a.force,inventory_only=a.inventory_only) if a.command=='supply' else run(a.root,recovery=a.recovery,plan_id=a.plan_id,slot_numbers=numbers,manual_run=a.manual_run,content_recovery=a.content_recovery,continue_pending=a.continue_pending,preserve_projects=a.preserve_projects) if a.command=='run' else execute(a.root,a.force,manual_run=a.manual_run)
    print(json.dumps(result,ensure_ascii=False))
    if result.get('state')=='insufficient_unique_inventory':raise SystemExit(result.get('error') or 'insufficient_unique_inventory')
