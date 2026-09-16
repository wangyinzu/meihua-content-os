"""Exclusive worker lease, verified local backup, safe restoration and stage readiness."""
import hashlib
import json
import shutil
import sqlite3
import uuid
from datetime import datetime,timedelta,timezone
from pathlib import Path
from content_os import dump,digest
from pipeline import iso


class LeaseBusy(RuntimeError):pass


def acquire(app,now,ttl=300):
    owner=uuid.uuid4().hex
    try:
        app.db.execute('BEGIN IMMEDIATE')
        old=app.db.execute('SELECT * FROM leases WHERE name="engine"').fetchone()
        if old and old['expires_at']>iso(now):raise LeaseBusy('已有运行中的工作进程')
        app.db.execute('INSERT INTO leases VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET owner=excluded.owner,expires_at=excluded.expires_at',('engine',owner,iso(now+timedelta(seconds=ttl))))
        app.db.commit();return owner
    except Exception:app.db.rollback();raise


def release(app,owner):
    with app.db:app.db.execute('DELETE FROM leases WHERE name="engine" AND owner=?',(owner,))


def backup(app,destination=None):
    base=Path(destination) if destination else app.root/'backups'
    base.mkdir(parents=True,exist_ok=True)
    folder=base/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:8])
    folder.mkdir()
    for name in ('content.sqlite','mock_remote.sqlite'):
        src=app.root/name
        if not src.exists():continue
        conn=app.db if name=='content.sqlite' else sqlite3.connect(src)
        dest=sqlite3.connect(folder/name)
        try:conn.backup(dest)
        finally:
            dest.close()
            if conn is not app.db:conn.close()
    paths=set()
    for a in app.rows('assets'):paths.add(Path(a['data']['path']))
    for l in app.rows('licenses'):
        if l['data'].get('evidence_file'):paths.add(Path(l['data']['evidence_file']))
    for p in app.root.iterdir():
        if p.is_file() and (p.suffix in ('.py','.json','.md','.cmd','.txt','.html','.yaml') or p.name=='Dockerfile'):paths.add(Path(p.name))
    if (app.root/'rules').exists():
        paths.update(p.relative_to(app.root) for p in (app.root/'rules').rglob('*') if p.is_file())
    for name in ('weekly','imports','ai_inputs'):
        if (app.root/name).exists():
            paths.update(p.relative_to(app.root) for p in (app.root/name).rglob('*') if p.is_file())
    for rel in paths:
        src=(app.root/rel).resolve()
        if not src.is_relative_to(app.root.resolve()) or not src.is_file():raise ValueError('备份引用了不存在或越界文件')
        dst=folder/rel;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst)
    manifest={str(p.relative_to(folder)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob('*') if p.is_file()}
    (folder/'backup-manifest.json').write_text(json.dumps({'files':manifest,'environment':app.environment,'created_at':iso(datetime.now(timezone.utc))},ensure_ascii=False,indent=2),encoding='utf-8')
    verify_backup(folder)
    with app.db:app.event('backup_verified',{'path':str(folder),'files':len(manifest)})
    return folder


def verify_backup(folder):
    folder=Path(folder).resolve()
    m=json.loads((folder/'backup-manifest.json').read_text(encoding='utf-8'))
    for rel,sha in m['files'].items():
        p=(folder/rel).resolve()
        if not p.is_relative_to(folder) or not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=sha:raise ValueError('备份校验失败：'+rel)
    db=sqlite3.connect(f'file:{(folder/"content.sqlite").as_posix()}?mode=ro',uri=True)
    try:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('备份数据库损坏')
        previous=''
        for r in db.execute('SELECT created_at,kind,data,previous_hash,hash FROM events ORDER BY id'):
            if r[3]!=previous or digest(list(r[:4]))!=r[4]:raise ValueError('审计链校验失败')
            previous=r[4]
    finally:db.close()
    return m


def restore(folder,target):
    folder,target=Path(folder).resolve(),Path(target).resolve()
    m=verify_backup(folder)
    if target.exists():raise ValueError('恢复目标必须是全新目录，禁止覆盖现有系统')
    target.mkdir(parents=True)
    for rel in m['files']:
        src=folder/rel;dst=target/rel;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst)
    db=sqlite3.connect(target/'content.sqlite')
    with db:
        db.execute('UPDATE settings SET value="true" WHERE key="paused"')
        db.execute('DELETE FROM leases')
        db.execute('UPDATE publish_jobs SET state="unknown",lease_until=NULL,worker=NULL,error="恢复后先对账" WHERE state="submitting"')
    db.close()
    from pipeline import Runtime
    restored=Runtime(target)
    try:
        with restored.db:restored.event('restored_paused',{'backup':str(folder),'reconcile_inflight':True})
    finally:restored.close()
    return target


def readiness(app):
    days=app.db.execute('SELECT DISTINCT substr(started_at,1,10) d FROM runtime_runs WHERE status="ok" AND environment="production" AND integration_verified=1').fetchall()
    dates={datetime.fromisoformat(r['d']).date() for r in days}
    current=datetime.now(timezone.utc).date();streak=0
    while current in dates:streak+=1;current-=timedelta(days=1)
    incidents=app.db.execute('SELECT COUNT(*) FROM incidents WHERE severity="major"').fetchone()[0]
    integrations=all(app.adapter(p).capabilities()['status']=='active_verified' for p in ('douyin','xiaohongshu'))
    restore_test=app.setting('restore_drill_passed') is True
    attestation=app.setting('safety_attestation') or {}
    safety=bool(attestation.get('evidence') and attestation.get('verified_by')) and all(attestation.get(k)==0 for k in ('duplicate_publications','major_fact_errors','unlicensed_publications'))
    real_posts=app.db.execute('SELECT COUNT(*) FROM publish_jobs WHERE state="published" AND environment="production"').fetchone()[0]
    report={'real_consecutive_days':streak,'major_incidents':incidents,'official_integrations_verified':integrations,'restore_drill_passed':restore_test,'safety_attestation_verified':safety,'actual_publications':real_posts,'stage3_allowed':app.environment=='production' and streak>=30 and incidents==0 and integrations and restore_test and safety and real_posts>0,'simulation_is_not_real_30_days':True}
    return report
