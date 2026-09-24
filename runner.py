"""CLI worker. Mock is local only; production integrations always fail closed."""
import argparse
import json
import signal
import sys
import time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from content_os import ROOT,dump,utcnow
from pipeline import Runtime,iso,parse
from fixtures import init_mock,index_assets
from analytics import collect,analyze
from operations import acquire,release,LeaseBusy,backup,restore,readiness


def tick(app,now=None,make_backup=True):
    now=now or datetime.now(timezone.utc)
    # Lock uses wall time, not simulation time, so accelerated demos cannot steal leases.
    owner=acquire(app,datetime.now(timezone.utc),ttl=1800)
    run=None
    try:
        app.reload_config();app.clock=now
        from image_policy import migrate
        migrate(app)
        with app.db:
            run=app.db.execute('INSERT INTO runtime_runs(started_at,status,environment,integration_verified) VALUES(?,?,?,?)',(utcnow(),'running',app.environment,int(all(app.integration_ready(p) for p in ('douyin','xiaohongshu'))))).lastrowid
        if not app.setting('paused'):
            if app.environment in ('mock','production') and app.config.get('public_collection',{}).get('enabled'):
                from public_assets import collect as collect_public
                collect_public(app)
            index_assets(app)
            if app.config.get('ai_enabled'):
                from ai_decision import scheduled
                scheduled(app,now)
            app.prepare(now)
            app.publish_due(now)
            collect(app,now)
            analyze(app,now)
            from learning import review_all
            review_all(app)
            from maintenance import weekly
            weekly(app,now)
        if make_backup:
            last=app.setting('last_backup_at')
            if not last or datetime.now(timezone.utc)-parse(last)>=timedelta(hours=app.config['backup_hours']):
                location=backup(app)
                with app.db:app.db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('last_backup_at',dump(utcnow())))
        with app.db:app.db.execute('UPDATE runtime_runs SET finished_at=?,status="ok" WHERE id=?',(utcnow(),run))
        result=app.dashboard();result['readiness']=readiness(app)
        from maintenance import alerts
        alerts(app,now)
        return result
    except Exception as e:
        app.db.rollback()
        if run:
            with app.db:app.db.execute('UPDATE runtime_runs SET finished_at=?,status="failed",error=? WHERE id=?',(utcnow(),type(e).__name__,run))
        app.notify('worker:'+type(e).__name__,'error','工作进程失败：'+type(e).__name__);app.dashboard()
        from maintenance import alerts
        alerts(app,now)
        raise
    finally:release(app,owner)


def demo(target):
    app=init_mock(target)
    try:
        now=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
        # Event clock advances only in the sandbox. It never satisfies real 30-day readiness.
        tick(app,now,False)
        until=now+timedelta(days=22)
        while now<=until:
            now+=timedelta(hours=1)
            app.clock=now
            app.publish_due(now)
            collect(app,now)
        report=analyze(app,now)
        app.plan()
        app.dashboard()
        location=backup(app)
        result={'environment':'mock','simulated_hours':529,'jobs':[dict(r) for r in app.db.execute('SELECT state,COUNT(*) count FROM publish_jobs GROUP BY state')],'snapshots':app.db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0],'analysis_samples':report['sample_count'],'backup':str(location),'real_stage3':readiness(app),'third_party_rights':{p:app.review(app.generate('villa-dr'),p,False)['status'] for p in ('douyin','xiaohongshu')}}
        (app.root/'演示结果.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        return result
    finally:app.close()


def main():
    parser=argparse.ArgumentParser(description='美华建设 Content OS 本地运行器')
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--mock',action='store_true',help='使用独立 sandbox，不修改真实台账')
    sub=parser.add_subparsers(dest='command',required=True)
    for name in ('tick','worker','pause','resume','backup','status','demo','reconcile'):sub.add_parser(name)
    rs=sub.add_parser('restore');rs.add_argument('backup',type=Path);rs.add_argument('target',type=Path)
    ack=sub.add_parser('ack');ack.add_argument('notice_id',type=int)
    approve=sub.add_parser('approve');approve.add_argument('content_id');approve.add_argument('platform',choices=['douyin','xiaohongshu']);approve.add_argument('--actor',required=True)
    rights=sub.add_parser('approve-publish-rights');rights.add_argument('project_id');rights.add_argument('platform',choices=['douyin','xiaohongshu']);rights.add_argument('--owner',required=True);rights.add_argument('--evidence',required=True);rights.add_argument('--rationale',required=True);rights.add_argument('--confirm-owner',action='store_true')
    cancel=sub.add_parser('cancel');cancel.add_argument('job_id',type=int)
    args=parser.parse_args()
    if args.command=='restore':print(restore(args.backup,args.target));return
    target=args.root/'sandbox' if args.mock else args.root
    if args.command=='demo':
        if not args.mock:raise ValueError('演示必须显式指定 --mock')
        print(json.dumps(demo(target),ensure_ascii=False,indent=2));return
    app=init_mock(target) if args.mock else Runtime(target)
    stop=False
    def stop_worker(*_):
        nonlocal stop
        stop=True
    try:
        if args.command=='worker':
            signal.signal(signal.SIGINT,stop_worker)
            signal.signal(signal.SIGTERM,stop_worker)
            while not stop:
                try:tick(app)
                except LeaseBusy:pass
                except Exception:pass  # Persisted to notices/run log, bounded retry at next tick.
                for _ in range(app.config['tick_seconds']):
                    if stop:break
                    time.sleep(1)
            result={'worker':'stopped'}
        elif args.command=='tick':result=tick(app)
        elif args.command in ('pause','resume'):
            app.pause(args.command=='pause');result=app.dashboard()
        elif args.command=='backup':
            owner=acquire(app,datetime.now(timezone.utc),600)
            try:result=str(backup(app))
            finally:release(app,owner)
        elif args.command=='approve':result=app.approve(args.content_id,args.platform,args.actor)
        elif args.command=='approve-publish-rights':result=app.approve_publish_rights(args.project_id,args.platform,args.owner,args.evidence,args.rationale,args.confirm_owner)
        elif args.command=='reconcile':app.reconcile(datetime.now(timezone.utc));result=app.dashboard()
        elif args.command=='cancel':app.cancel(args.job_id,datetime.now(timezone.utc));result=app.dashboard()
        elif args.command=='ack':
            with app.db:
                app.db.execute('UPDATE notices SET ack_at=? WHERE id=?',(utcnow(),args.notice_id))
                app.event('notice_acknowledged',{'id':args.notice_id})
            result=app.dashboard()
        else:result=app.dashboard()|{'readiness':readiness(app)}
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
    finally:app.close()


if __name__=='__main__':main()
