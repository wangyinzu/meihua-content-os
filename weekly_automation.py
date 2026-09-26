"""Resumable 7-day, primary-plus-backup production orchestration."""
import argparse,json,os,subprocess
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from content_os import dump,utcnow
from fixtures import init_mock
from live_ai_dry_run import PreparationRuntime
from persistence import GitHubBranchStore,export_state
from public_assets import collect as discover
from durable_assets import GitHubReleaseStore,sync_qualified
from architecture_source_registry import active_source_urls
from six_project_production import durable_candidates,transfer,produce

TZ=ZoneInfo('Asia/Shanghai')
TERMINAL=('needs_approval','ready_to_publish','rights_pending','production_complete')
SUPPLY_WEEKDAY=3  # Thursday, datetime.weekday()
PRODUCTION_WEEKDAYS={4,5,6}  # Friday through Sunday
WEEKLY_BUDGET={'daily_cost':100,'weekly_cost':100,'dry_run_total_cost':100}

def authorize_budget(root):
    if os.environ.get('WEEKLY_PERIOD_BUDGET_100')!='1':raise ValueError('weekly_budget_authorization_required')
    path=Path(root)/'live_ai'/'ai_config.json';config=json.loads(path.read_text(encoding='utf-8'))
    config.update(WEEKLY_BUDGET);path.write_text(dump(config),encoding='utf-8')
    return dict(WEEKLY_BUDGET)

def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS weekly_plans(
      id TEXT PRIMARY KEY,week_start TEXT NOT NULL,timezone TEXT NOT NULL,state TEXT NOT NULL,
      expected INTEGER NOT NULL,completed INTEGER NOT NULL DEFAULT 0,failed INTEGER NOT NULL DEFAULT 0,
      started_at TEXT NOT NULL,updated_at TEXT NOT NULL,error TEXT);
    CREATE TABLE IF NOT EXISTS weekly_slots(
      plan_id TEXT NOT NULL REFERENCES weekly_plans(id),day TEXT NOT NULL,
      role TEXT NOT NULL CHECK(role IN ('primary','backup')),content_id TEXT,
      project_id TEXT NOT NULL,status TEXT NOT NULL,ordinal INTEGER NOT NULL,
      PRIMARY KEY(plan_id,day,role),UNIQUE(plan_id,project_id));
    ''')

def next_monday(now):
    local=now.astimezone(TZ).date()
    return local+timedelta(days=(7-local.weekday())%7 or 7)

def active(app):
    return app.db.execute("SELECT * FROM weekly_plans WHERE state IN ('supplying','producing','recoverable') ORDER BY week_start DESC LIMIT 1").fetchone()

def create_plan(app,project_ids,now,plan_id=None):
    if plan_id:
        row=app.db.execute('SELECT week_start FROM weekly_plans WHERE id=?',(plan_id,)).fetchone()
        if not row:raise ValueError('weekly_plan_missing')
        start=date.fromisoformat(row['week_start']);ident=plan_id
    else:start=next_monday(now);ident='week-'+start.isoformat()
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO weekly_plans VALUES(?,?,?,"producing",14,0,0,?,?,NULL)',(ident,start.isoformat(),'Asia/Shanghai',utcnow(),utcnow()))
        app.db.execute('UPDATE weekly_plans SET state="producing",updated_at=?,error=NULL WHERE id=?',(utcnow(),ident))
        for i,pid in enumerate(project_ids[:14]):
            primary=i<7;day=(start+timedelta(days=i if primary else i-7)).isoformat();role='primary' if primary else 'backup'
            app.db.execute('INSERT OR IGNORE INTO weekly_slots VALUES(?,?,?,?,?,?,?)',(ident,day,role,None,pid,'pending',i))
        app.event('weekly_plan_created',{'plan_id':ident,'week_start':start.isoformat(),'slots':14,'timezone':'Asia/Shanghai'})
    return ident

def create_supply_checkpoint(app,now):
    start=next_monday(now);ident='week-'+start.isoformat()
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO weekly_plans VALUES(?,?,?,"supplying",14,0,0,?,?,NULL)',(ident,start.isoformat(),'Asia/Shanghai',utcnow(),utcnow()))
        app.event('weekly_supply_started',{'plan_id':ident,'week_start':start.isoformat(),'required':14,'timezone':'Asia/Shanghai'})
    return ident

def supply(root,now=None,force=False,inventory_only=False):
    now=now or datetime.now(timezone.utc);root=Path(root)
    public=init_mock(root/'public_test',base=root,count=0);app=PreparationRuntime(root/'live_ai')
    try:
        schema(app);current=active(app)
        if current and current['state']!='supplying':return {'state':current['state'],'plan_id':current['id'],'reused':True}
        if not current:
            if not force and now.astimezone(TZ).weekday()!=SUPPLY_WEEKDAY:return {'state':'not_due'}
            if not inventory_only:create_supply_checkpoint(app,now)
        qualified=durable_candidates(public)
        if len(qualified)<14:
            collection=public.config.get('public_collection',{})
            collection.update(enabled=True,sources=active_source_urls(),projects_per_run=4,daily_download_mb=96)
            public.config['public_collection']=collection
            public.config_path.write_text(json.dumps(public.config,ensure_ascii=False),encoding='utf-8')
            report=discover(public,force=False)
            new_candidates=set(report.get('inventory',{}).get('candidate_project_ids',[]))
            if new_candidates:sync_qualified(public,GitHubReleaseStore(),new_candidates)
            qualified=durable_candidates(public)
        if len(qualified)<14:
            with app.db:app.event('weekly_supply_insufficient',{'qualified':len(qualified),'required':14})
            return {'state':'needs_assets','qualified':len(qualified),'required':14}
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

def run(root,now=None,producer=produce,persist=True):
    now=now or datetime.now(timezone.utc);root=Path(root);app=PreparationRuntime(root/'live_ai')
    try:
        from model_adapter import schema as ai_schema
        ai_schema(app);schema(app);app.weekly_ai_calls_at_start=app.db.execute('SELECT COUNT(*) FROM ai_calls WHERE environment=?',(app.environment,)).fetchone()[0];plan=active(app)
        if not plan:return {'state':'no_active_plan'}
        results=[]
        for slot in app.db.execute('SELECT * FROM weekly_slots WHERE plan_id=? ORDER BY ordinal',(plan['id'],)).fetchall():
            if slot['status'] in TERMINAL:continue
            app.weekly_slot_context={'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],'project_id':slot['project_id']}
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
            try:r=producer(app,slot['project_id'],now,auto_approve=False,automated=True)
            except Exception as exc:r={'project_id':slot['project_id'],'status':'recoverable','reason':type(exc).__name__}
            status=r.get('status','recoverable')
            if status not in TERMINAL:status='recoverable'
            with app.db:
                app.db.execute('UPDATE weekly_slots SET content_id=?,status=? WHERE plan_id=? AND day=? AND role=?',(r.get('content_id'),status,plan['id'],slot['day'],slot['role']))
                state,done,failed=refresh(app,plan['id'],r.get('reason'))
                app.event('weekly_slot_updated',{'plan_id':plan['id'],'day':slot['day'],'role':slot['role'],'project_id':slot['project_id'],'content_id':r.get('content_id'),'status':status})
            results.append(r)
            if persist:
                GitHubBranchStore().save(export_state(root));notify_projection()
        state,done,failed=refresh(app,plan['id'])
        with app.db:app.event('weekly_plan_checkpoint',{'plan_id':plan['id'],'state':state,'completed':done,'failed':failed,'publishing_disabled':True})
        return {'plan_id':plan['id'],'state':state,'completed':done,'failed':failed,'results':results,'publishing_disabled':True}
    finally:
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

def execute(root,force=False):
    root=Path(root);result=supply(root,force=force)
    if result.get('state')=='producing' or result.get('reused'):result=run(root)
    GitHubBranchStore().save(export_state(root));return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['supply','run','execute']);p.add_argument('--root',type=Path,default=Path('runtime'));p.add_argument('--force',action='store_true');p.add_argument('--inventory-only',action='store_true');a=p.parse_args()
    result=supply(a.root,force=a.force,inventory_only=a.inventory_only) if a.command=='supply' else run(a.root) if a.command=='run' else execute(a.root,a.force)
    print(json.dumps(result,ensure_ascii=False))
