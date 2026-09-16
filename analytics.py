"""Timestamped analytics with null semantics and conservative, bounded recommendations."""
import json
import statistics
from datetime import timedelta
from pipeline import iso,parse
from content_os import digest,dump

WINDOWS={'24h':24,'72h':72,'7d':168}
METRICS=('exposure','views','likes','saves','comments','shares','follows')


def save_snapshot(app,job,window,data,collected_at):
    if window not in WINDOWS:raise ValueError('未知快照窗口')
    if job['environment']!=app.environment:raise ValueError('跨环境快照禁止写入')
    expected='mock' if job['environment']=='mock' else 'official'
    if data.get('source')!=expected:raise ValueError('真实/模拟数据源禁止混入')
    for key in METRICS:
        value=data.get(key)
        if value is not None and (type(value) is not int or value<0):raise ValueError('指标必须为非负整数或 null')
    if not data.get('definition') or data.get('denominator') not in ('views','exposure'):raise ValueError('缺少指标口径')
    due=parse(job['published_at'])+timedelta(hours=WINDOWS[window])
    if collected_at<due:raise ValueError('未到采样时间，不能伪造未来快照')
    quality='on_time' if collected_at<=due+timedelta(hours=app.config['snapshot_grace_hours']) else 'late'
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO snapshots VALUES(?,?,?,?,?,?)',(job['id'],window,iso(due),iso(collected_at),dump(data),quality))
        app.event('analytics_snapshot',{'job_id':job['id'],'window':window,'quality':quality,'source':expected,'at':iso(collected_at)})
    from learning import sync
    sync(app)


def collect(app,now):
    for job in app.db.execute('SELECT * FROM publish_jobs WHERE state="published"').fetchall():
        for window,hours in WINDOWS.items():
            if app.db.execute('SELECT 1 FROM snapshots WHERE job_id=? AND window=?',(job['id'],window)).fetchone():continue
            if now<parse(job['published_at'])+timedelta(hours=hours):continue
            try:
                data=app.adapter(job['platform']).metrics(job['external_id'],window,iso(now))
                save_snapshot(app,job,window,data,now)
            except Exception as e:app.notify('analytics:'+str(job['id'])+':'+window,'warning',str(e),now)


def analyze(app,now,apply_mock=True):
    cutoff=iso(now-timedelta(days=60))
    rows=app.db.execute('SELECT s.*,j.platform,j.environment,j.published_at,j.content_id FROM snapshots s JOIN publish_jobs j ON j.id=s.job_id WHERE s.window="7d" AND s.quality="on_time" AND j.published_at>=? AND j.published_at<=? AND s.collected_at<=?',(cutoff,iso(now),iso(now))).fetchall()
    samples=[]
    for r in rows:
        metrics=json.loads(r['data'])
        if r['environment']!=app.environment or metrics.get('source')!=('official' if app.environment=='production' else 'mock'):continue
        h=app.db.execute('SELECT data FROM history WHERE id=?',('runtime-'+str(r['job_id']),)).fetchone()
        if not h:continue
        history=json.loads(h['data'])
        denominator=metrics.get(metrics.get('denominator'))
        if not denominator or metrics.get('saves') is None:continue
        samples.append({'platform':r['platform'],'source':metrics['source'],'denominator':metrics['denominator'],'traffic':metrics.get('traffic_type'),'job_id':r['job_id'],'save_rate':metrics['saves']/denominator,'topic_family':history.get('topic_family'),'cover_type':history.get('cover_type'),'asset_type':history.get('asset_type'),'format':history.get('format')})
    comparisons=[]; recommendations={}
    for platform in ('douyin','xiaohongshu'):
        pool=[x for x in samples if x['platform']==platform]
        # Never pool distinct definitions or paid and organic exposure.
        cohorts={(x['source'],x['denominator'],x['traffic']) for x in pool}
        for cohort in sorted(cohorts,key=str):
            cohort_samples=[x for x in pool if (x['source'],x['denominator'],x['traffic'])==cohort]
            for dimension in ('topic_family','cover_type','asset_type','format'):
                groups={x[dimension] for x in cohort_samples}
                for group in sorted(groups,key=str):
                    a=[x['save_rate'] for x in cohort_samples if x[dimension]==group]
                    b=[x['save_rate'] for x in cohort_samples if x[dimension]!=group]
                    qualified=len(cohort_samples)>=app.config['minimum_strategy_samples'] and len(a)>=4 and len(b)>=4
                    delta=0.0
                    if qualified:
                        ma,mb=statistics.median(a),statistics.median(b)
                        if ma>mb*1.1:delta=app.config['strategy_max_delta']
                        elif ma<mb*.9:delta=-app.config['strategy_max_delta']
                    comparisons.append({'platform':platform,'cohort':cohort,'dimension':dimension,'group':group,'n':len(a),'other_n':len(b),'median_save_rate':statistics.median(a),'qualified':qualified,'suggested_delta':delta,'interpretation':'编辑排序建议，非因果结论；不更改品牌规则'})
                    if qualified and dimension=='topic_family':recommendations.setdefault(group,[]).append(delta)
    duplicates={}
    for h in app.rows('history'):
        k=h['platform']+':'+str(h['data'].get('topic_family',h['data'].get('topic')))
        duplicates[k]=duplicates.get(k,0)+1
    weights={k:sum(v)/len(v) for k,v in recommendations.items()}
    report={'environment':app.environment,'sample_count':len(samples),'sample_window':'7d on_time / last 60 days','comparisons':comparisons,'topic_frequency':duplicates,'suggested_weights':weights,'applied':False,'warning':'MOCK 数据仅验证算法，不能作为美华真实运营策略依据' if app.environment=='mock' else '小样本不调整；跨平台不直接比较；真实策略改变需批准','generated_at':iso(now)}
    # Re-running on the same samples cannot compound ranking changes.
    signature=digest({'environment':app.environment,'samples':sorted((s['job_id'],s['save_rate']) for s in samples),'weights':weights})
    if not app.db.execute('SELECT 1 FROM strategies WHERE id=?',(signature,)).fetchone():
        if app.environment=='mock' and apply_mock and weights:
            prior=app.setting('strategy_weights') or {}
            updated={k:max(-.3,min(.3,prior.get(k,0)+v)) for k,v in weights.items()}
            report['applied']=True
            with app.db:app.db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('strategy_weights',dump(updated)))
        with app.db:
            app.db.execute('INSERT INTO strategies VALUES(?,?,?,?,?)',(signature,iso(now),app.environment,dump(report),int(report['applied'])))
            app.event('strategy_review',{'id':signature,'applied':report['applied'],'sample_count':len(samples)})
    (app.root/'analytics_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report
