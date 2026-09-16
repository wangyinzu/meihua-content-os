"""API-independent weekly reports, human-reviewed data imports and alert outbox."""
import argparse
import hashlib
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from datetime import datetime, timedelta, timezone
from content_os import dump
from pipeline import Runtime, iso, parse
from analytics import analyze, save_snapshot


def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS alert_delivery(notice_id INTEGER PRIMARY KEY,state TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,next_at TEXT,updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS weekly_reports(week TEXT PRIMARY KEY,path TEXT NOT NULL,created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS metric_imports(hash TEXT PRIMARY KEY,job_id INTEGER NOT NULL,window TEXT NOT NULL,actor TEXT NOT NULL,created_at TEXT NOT NULL);
    ''')


def weekly(app, now):
    schema(app)
    week = now.strftime('%G-W%V')
    if app.db.execute('SELECT 1 FROM weekly_reports WHERE week=?', (week,)).fetchone():
        return False
    report = analyze(app, now)
    report['week'] = week
    report['window_note'] = '周初生成一次；分析过去60天可比的7日快照，非本周即时成效'
    folder = app.root / 'weekly'
    folder.mkdir(exist_ok=True)
    path = folder / (week + '.json')
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    with app.db:
        app.db.execute('INSERT INTO weekly_reports VALUES(?,?,?)', (week, str(path.relative_to(app.root)), iso(now)))
        app.event('weekly_report', {'week': week, 'samples': report['sample_count']})
    return True


def approve_strategy(app, signature, actor, now):
    if not actor.strip():
        raise ValueError('需要审批人')
    row = app.db.execute('SELECT * FROM strategies WHERE id=?', (signature,)).fetchone()
    if not row or row['environment'] != app.environment or row['applied']:
        raise ValueError('策略不存在、环境不匹配或已应用')
    report = json.loads(row['report'])
    if now - parse(row['created_at']) > timedelta(days=7):
        raise ValueError('策略已过期，请重新复盘')
    weights = report.get('suggested_weights', {})
    if report['sample_count'] < app.config['minimum_strategy_samples'] or not weights:
        raise ValueError('样本不足或没有可执行建议')
    prior = app.setting('strategy_weights') or {}
    for key, value in weights.items():
        if not isinstance(value, (int, float)) or abs(value) > app.config['strategy_max_delta']:
            raise ValueError('策略幅度越界')
        prior[key] = max(-.3, min(.3, prior.get(key, 0) + value))
    with app.db:
        app.db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('strategy_weights', dump(prior)))
        app.db.execute('UPDATE strategies SET applied=1 WHERE id=?', (signature,))
        app.event('strategy_human_approved', {'id': signature, 'actor': actor})


def import_metrics(app, document, actor, now):
    """Document references a local official export; never treats mock data as real."""
    schema(app)
    if not actor.strip() or app.environment != 'production':
        raise ValueError('需要真实环境及人工核验人')
    job = app.db.execute('SELECT * FROM publish_jobs WHERE id=?', (document['job_id'],)).fetchone()
    if not job or job['environment'] != 'production' or job['state'] != 'published':
        raise ValueError('需要已核验的真实发布回执')
    if document['external_id'] != job['external_id'] or document['platform'] != job['platform']:
        raise ValueError('作品或平台不匹配')
    evidence = (app.root / document['evidence_file']).resolve()
    if not evidence.is_relative_to((app.root / 'imports').resolve()) or not evidence.is_file():
        raise ValueError('证据必须在 imports 目录')
    sha = hashlib.sha256(evidence.read_bytes()).hexdigest()
    if sha != document['evidence_sha256']:
        raise ValueError('原始导出文件校验失败')
    collected = parse(document['collected_at'])
    if collected > now:
        raise ValueError('不能导入未来数据')
    window = document['window']
    if app.db.execute('SELECT 1 FROM snapshots WHERE job_id=? AND window=?', (job['id'], window)).fetchone():
        raise ValueError('该窗口已有快照，禁止覆盖')
    data = dict(document['metrics'])
    data.update(source='official', collection_method='manual_official_export', verified_by=actor,
                evidence_sha256=sha, evidence_file=document['evidence_file'])
    save_snapshot(app, job, window, data, collected)
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO metric_imports VALUES(?,?,?,?,?)',
                       (hashlib.sha256(dump(document).encode()).hexdigest(), job['id'], window, actor, iso(now)))
        app.event('official_export_imported', {'job_id': job['id'], 'window': window, 'evidence_sha256': sha, 'actor': actor})


def send_alert(message):
    """SMTP over TLS; secrets only from process environment; no project content."""
    email = EmailMessage()
    email['From'] = os.environ['MEIHUA_ALERT_FROM']
    email['To'] = os.environ['MEIHUA_ALERT_TO']
    email['Subject'] = 'Meihua Content OS: action required'
    email.set_content(message)
    with smtplib.SMTP_SSL(os.environ['MEIHUA_SMTP_HOST'], int(os.environ.get('MEIHUA_SMTP_PORT', '465')),
                          context=ssl.create_default_context(), timeout=15) as client:
        client.login(os.environ['MEIHUA_SMTP_USER'], os.environ['MEIHUA_SMTP_PASSWORD'])
        client.send_message(email)


def alerts(app, now, sender=None):
    schema(app)
    # Explicit switch and approved destination required. Mock cannot send externally.
    if app.environment != 'production' or (sender is None and os.environ.get('MEIHUA_ALERT_ENABLED') != '1'):
        return 0
    if sender is None and not all(os.environ.get(k) for k in ('MEIHUA_ALERT_FROM','MEIHUA_ALERT_TO','MEIHUA_SMTP_HOST','MEIHUA_SMTP_USER','MEIHUA_SMTP_PASSWORD')):
        return 0
    count = 0
    for notice in app.db.execute('SELECT id,severity FROM notices WHERE ack_at IS NULL ORDER BY id LIMIT 10').fetchall():
        old = app.db.execute('SELECT * FROM alert_delivery WHERE notice_id=?', (notice['id'],)).fetchone()
        if old and (old['state'] in ('sent', 'unknown', 'sending') or old['attempts'] >= 3 or (old['next_at'] and parse(old['next_at']) > now)):
            continue
        with app.db:
            app.db.execute('INSERT INTO alert_delivery VALUES(?,"sending",1,NULL,?) ON CONFLICT(notice_id) DO UPDATE SET state="sending",attempts=attempts+1,updated_at=excluded.updated_at', (notice['id'], iso(now)))
        state = 'sent'
        try:
            (sender or send_alert)(f"Environment: production. Notice #{notice['id']}. Severity: {notice['severity']}. Open your private Content OS console to review.")
            count += 1
        except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, ConnectionRefusedError):
            state = 'retry_wait'  # Definite failure before acceptance.
        except Exception:
            state = 'unknown'  # Timeout after DATA can already mean delivery; don't duplicate.
        with app.db:
            app.db.execute('UPDATE alert_delivery SET state=?,next_at=?,updated_at=? WHERE notice_id=?', (state, iso(now+timedelta(hours=1)), iso(now), notice['id']))
            app.event('alert_delivery', {'notice_id': notice['id'], 'state': state})
    return count


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--root', type=Path, required=True)
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('weekly')
    sub.add_parser('alerts')
    a = sub.add_parser('approve-strategy'); a.add_argument('id'); a.add_argument('--actor', required=True)
    a = sub.add_parser('import-metrics'); a.add_argument('file', type=Path); a.add_argument('--actor', required=True)
    args = p.parse_args(); app = Runtime(args.root); now = datetime.now(timezone.utc)
    from operations import acquire, release
    owner = acquire(app,now,600)
    try:
        if args.command == 'weekly': weekly(app, now)
        elif args.command == 'alerts': alerts(app, now)
        elif args.command == 'approve-strategy': approve_strategy(app, args.id, args.actor, now)
        else: import_metrics(app, json.loads(args.file.read_text(encoding='utf-8')), args.actor, now)
    finally:
        release(app,owner)
        app.close()
