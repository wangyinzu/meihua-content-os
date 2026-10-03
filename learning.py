"""Evidence-bound, environment-scoped memory. No model can activate a strategy."""
import json
from collections import Counter
from urllib.parse import urlsplit
from typing import Protocol
from content_os import dump, digest, utcnow

DIMENSIONS = ('architecture_type','style','materials','space_type','visual_features',
              'cover_type','title_structure','copy_strategy','topic','topic_family',
              'image_count','image_order','platform','published_at','asset_type')
EXPERIMENT_DIMENSIONS = set(DIMENSIONS) - {'published_at','platform','asset_type'} | {'publish_time'}


def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS content_memory(id TEXT PRIMARY KEY,environment TEXT NOT NULL,data TEXT NOT NULL,updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS strategy_memory(id TEXT NOT NULL,version INTEGER NOT NULL,environment TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(id,version));
    CREATE TABLE IF NOT EXISTS experiments(id TEXT PRIMARY KEY,environment TEXT NOT NULL,data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS experiment_assignments(experiment_id TEXT NOT NULL,job_id INTEGER NOT NULL,arm TEXT NOT NULL,assigned_at TEXT NOT NULL,PRIMARY KEY(experiment_id,job_id));
    CREATE TABLE IF NOT EXISTS semantic_index(id TEXT PRIMARY KEY,environment TEXT NOT NULL,kind TEXT NOT NULL,data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS definition_versions(kind TEXT NOT NULL,version TEXT NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(kind,version));
    ''')


def version_definition(app, kind, data):
    schema(app)
    version=digest(data)
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO definition_versions VALUES(?,?,?,?)',(kind,version,dump(data),utcnow()))
    return version


def sync_production(app):
    """Completed packages are internal quality evidence, never market feedback."""
    if app.environment!=(app.setting('environment') or 'production'):return
    if not app.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='weekly_slots'").fetchone():return
    projects={p['id']:p['data'] for p in app.rows('projects')}
    assets={a['id']:a['data'] for a in app.rows('assets')}
    from ai_decision import copy_opening
    failure_history={};decisions={};review_findings={}
    for event in app.db.execute("SELECT data FROM events WHERE kind='weekly_slot_auto_recovery' ORDER BY id"):
        data=json.loads(event[0])
        if data.get('reason'):
            failure_history.setdefault((data.get('plan_id'),data.get('project_id')),[]).append({k:data.get(k) for k in ('reason','attempts','replacement_count')})
    if app.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_decisions'").fetchone():
        for decision in app.db.execute('SELECT result FROM ai_decisions WHERE environment=? ORDER BY at DESC',(app.environment,)):
            result=json.loads(decision[0]);decisions.setdefault(result.get('selected_project'),[]).append(result)
    if app.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_call_admission'").fetchone():
        from nine_image_ai import normalize_review
        from model_adapter import AIUnavailable
        for row in app.db.execute('''SELECT a.content_id,a.result FROM ai_call_admission a JOIN ai_calls c ON c.id=a.call_id
                WHERE c.environment=? AND a.task_type='ai_review' AND a.result IS NOT NULL ORDER BY c.at''',(app.environment,)):
            try:issues=normalize_review(json.loads(row['result'])).get('issues',[])
            except AIUnavailable:issues=[]
            for issue in issues:
                if isinstance(issue,dict) and issue.get('category') in ('image_text_mismatch','content_quality'):
                    review_findings.setdefault(row['content_id'],[]).append(issue)
    for slot in app.db.execute("SELECT * FROM weekly_slots WHERE status IN ('production_complete','rights_pending','needs_approval','ready_to_publish') AND content_id IS NOT NULL").fetchall():
        cid=slot['content_id'];pid=slot['project_id'];project=projects.get(pid,{})
        visual=app.visual_package(cid)
        if not visual:continue
        if app.environment=='production' and (project.get('test_only') or any(assets.get(a,{}).get('origin')=='generated_test_fixture' for a in visual.get('asset_ids',[]))):continue
        copies={};reviews={}
        for platform in ('douyin','xiaohongshu'):
            row=app.db.execute('SELECT data,version,created_at FROM revisions WHERE content_id=? AND platform=? ORDER BY version DESC LIMIT 1',(cid,platform)).fetchone()
            if not row:continue
            draft=json.loads(row['data'])
            if not isinstance(draft.get('body'),str) or not draft['body'].strip():continue
            copies[platform]={k:draft.get(k) for k in ('title','body','hashtags')}
            copies[platform].update(version=row['version'],created_at=row['created_at'],opening=copy_opening(draft['body']))
            review=app.db.execute('SELECT data FROM reviews WHERE content_id=? AND platform=? AND version=? ORDER BY id DESC LIMIT 1',(cid,platform,row['version'])).fetchone()
            reviewed=json.loads(review[0]) if review else {}
            reviews[platform]={'internal_production_status':reviewed.get('internal_production_status'),
                               'quality_blocks':[b for b in reviewed.get('hard_blocks',[]) if b.get('code') not in ('approval','rights','publishing_disabled')]}
        if len(copies)!=2:continue
        failures=failure_history.get((slot['plan_id'],pid),[])
        independent=None
        for result in decisions.get(pid,[]):
            if all(all(result.get('platforms',{}).get(pl,{}).get(k)==copies[pl][k] for k in ('title','body')) for pl in copies):
                independent=result.get('independent_review');break
        record={'id':'production:'+cid,'kind':'production_quality','environment':app.environment,
                'content_id':cid,'project_id':pid,'plan_id':slot['plan_id'],'day':slot['day'],'role':slot['role'],
                'source_url':project.get('source'),'features':{k:project.get(k) for k in DIMENSIONS if project.get(k) is not None},
                'visual_package':visual,'visual_features':{a:assets.get(a,{}).get('visual') or assets.get(a,{}).get('visual_features') for a in visual['asset_ids']},
                'copies':copies,'review':reviews,'independent_review':independent,
                'review_findings':review_findings.get(cid,[]),'failures':failures,'market_feedback':False}
        ident=record['id'];payload=dump(record)
        app.db.execute('''INSERT INTO content_memory VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            data=excluded.data,updated_at=excluded.updated_at WHERE content_memory.data!=excluded.data''',(ident,app.environment,payload,utcnow()))
        app.db.execute('INSERT OR REPLACE INTO semantic_index VALUES(?,?,?,?)',(ident,app.environment,'production_content',payload))


def production_context(app):
    with app.db:sync_production(app)
    rows=[json.loads(r[0]) for r in app.db.execute('SELECT data FROM content_memory WHERE environment=? ORDER BY updated_at DESC,id',(app.environment,))]
    rows=[r for r in rows if r.get('kind')=='production_quality']
    sources=Counter();features=Counter();failures=Counter()
    for row in rows:
        host=urlsplit(row.get('source_url') or '').hostname
        if host:sources[host.removeprefix('www.')]+=1
        for k in ('architecture_type','style','materials','space_type','topic_family'):
            value=row.get('features',{}).get(k)
            for v in value if isinstance(value,list) else [value]:
                if isinstance(v,str) and v:features[k+':'+v]+=1
        for failure in row.get('failures',[]):
            if failure.get('reason'):failures[failure['reason']]+=1
        for finding in row.get('review_findings',[]):
            failures[finding['category']+':'+str(finding.get('message') or finding.get('description') or '')]+=1
    # Retrieval is bounded independently of the permanent durable records.
    examples=[];size=0
    for row in rows[:30]:
        example={k:row[k] for k in ('content_id','project_id','source_url','features','visual_package','review','independent_review','failures')}
        example['failures']=row['failures'][-5:]
        example['review_findings']=row.get('review_findings',[])[-5:]
        example['copies']={pl:{'title':copy['title'],'opening':copy['opening'],'body_excerpt':copy['body'][:500]} for pl,copy in row['copies'].items()}
        example['visual_features']={a:str(v)[:300] if v is not None else None for a,v in row['visual_features'].items()}
        size+=len(dump(example).encode('utf-8'))
        if size>20000:break
        examples.append(example)
    return {'history':examples,'source_preferences':dict(sources.most_common(32)),'project_features':dict(features.most_common(30)),
            'failure_patterns':dict(failures.most_common(12)),'note':'Internal production quality only. Completed/Review-passed is not audience feedback or market success; counts are observations, not causal strategy.'}


def recent_copy_openings(app,memory=None,exclude_content_id=None):
    from ai_decision import copy_opening
    if memory is None:sync(app)
    records=[json.loads(r[0]) for r in app.db.execute('SELECT data FROM content_memory WHERE environment=? ORDER BY updated_at DESC,id LIMIT 80',(app.environment,))]
    records=[r for r in records if not exclude_content_id or r.get('content_id')!=exclude_content_id]
    openings=[c['opening'] for r in records if r.get('kind')=='production_quality' for c in r['copies'].values()]
    openings.extend(copy_opening(r['body']) for r in records if r.get('kind')!='production_quality' and isinstance(r.get('body'),str))
    return list(dict.fromkeys(x for x in openings if x))


def copy_history_context(app,memory=None,exclude_content_id=None):
    openings=recent_copy_openings(app,memory,exclude_content_id)
    examples=[];size=0
    for opening in openings:
        size+=len(opening.encode('utf-8'))
        if size>6000:break
        examples.append(opening)
    # Exact comparison remains complete when readable examples are truncated.
    return {'recent_copy_openings':examples,'recent_copy_opening_hashes':[digest(x) for x in openings]}


def rank_production_candidates(app,project_ids,memory):
    projects={p['id']:p['data'] for p in app.rows('projects')}
    def score(pid):
        p=projects.get(pid,{})
        host=(urlsplit(p.get('source') or '').hostname or '').removeprefix('www.')
        matches=0
        for k in ('architecture_type','style','materials','space_type','topic_family'):
            value=p.get(k)
            for v in value if isinstance(value,list) else [value]:
                if isinstance(v,str):matches+=memory['project_features'].get(k+':'+v,0)
        return matches,memory['source_preferences'].get(host,0)
    # Only reorder already eligible unique projects; no admission rules change.
    return sorted(project_ids,key=score,reverse=True)


def sync(app):
    """Keep internal quality and confirmed publishing evidence separate."""
    schema(app)
    projects={p['id']:p['data'] for p in app.rows('projects')}
    assets={a['id']:a['data'] for a in app.rows('assets')}
    with app.db:
        sync_production(app)
        for job in app.db.execute('SELECT * FROM publish_jobs WHERE state="published" AND environment=?',(app.environment,)).fetchall():
            history=app.db.execute('SELECT data FROM history WHERE id=?',('runtime-'+str(job['id']),)).fetchone()
            if not history or not job['permalink'] or not job['published_at']:continue
            h=json.loads(history[0])
            if h.get('source')!=app.environment:continue
            if app.environment=='production' and (job['permalink'].startswith('mock:') or h.get('asset_type')=='mock_diagram'):continue
            rev=app.db.execute('SELECT data FROM revisions WHERE content_id=? AND platform=? AND version=?',(job['content_id'],job['platform'],job['version'])).fetchone()
            if not rev:continue
            draft=json.loads(rev[0]);project=projects.get(h.get('project_id'),{})
            # Shared visuals may be absent from newer copy-only revisions.
            ids=draft.get('asset_ids') or [a for sha in h.get('asset_hashes',[]) for a,d in assets.items() if d['sha256']==sha]
            cover=draft.get('cover_asset') or h.get('cover_asset')
            if app.environment=='production' and (project.get('test_only') or any(assets.get(a,{}).get('origin')=='generated_test_fixture' for a in ids)):continue
            record={k:project.get(k) for k in DIMENSIONS}
            record.update(id=str(job['id']),content_id=job['content_id'],external_id=job['external_id'],
                          project_id=h.get('project_id'),platform=job['platform'],published_at=job['published_at'],
                          title=draft['title'],body=draft['body'],topic=h.get('topic'),image_count=len(ids),
                          image_order=draft.get('image_order') or draft.get('asset_ids') or h.get('image_order'),cover_asset=cover,
                          cover_features=assets.get(cover,{}).get('visual_features'),
                          feature_provenance='verified_project_fields_only; missing=null',
                          rule_version=draft['rule_version'],source=app.environment,snapshots={},metrics_extension={})
            for s in app.db.execute('SELECT * FROM snapshots WHERE job_id=?',(job['id'],)):
                metrics=json.loads(s['data'])
                if metrics.get('source')!=('official' if app.environment=='production' else 'mock'):continue
                record['snapshots'][s['window']]={'metrics':metrics,'collected_at':s['collected_at'],'quality':s['quality']}
            app.db.execute('INSERT INTO content_memory VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at',
                           (str(job['id']),app.environment,dump(record),utcnow()))
        for row in app.rows('assets'):
            p=projects.get(row['project_id'],{});a=row['data']
            # Mock-origin assets are not a real semantic retrieval corpus.
            if app.environment=='production' and (p.get('test_only') or a.get('origin')=='generated_test_fixture'):continue
            doc={k:a.get(k,p.get(k)) for k in DIMENSIONS}
            doc.update(project_id=row['project_id'],sha256=a['sha256'],pixels=a.get('pixels'),source_url=a.get('source_url'),
                       public_status=a.get('public_status'),usage_restriction=a.get('usage_restriction'),
                       evidence='metadata; not an AI visual interpretation',embedding=None,embedding_model=None)
            app.db.execute('INSERT OR REPLACE INTO semantic_index VALUES(?,?,?,?)',('asset:'+row['id'],app.environment,'asset',dump(doc)))
        for row in app.db.execute('SELECT * FROM content_memory WHERE environment=?',(app.environment,)).fetchall():
            if json.loads(row['data']).get('kind')!='production_quality':
                app.db.execute('INSERT OR REPLACE INTO semantic_index VALUES(?,?,?,?)',('content:'+row['id'],app.environment,'content',row['data']))
    version_definition(app,'rules',app.rows('rules'))
    version_definition(app,'runtime_config',app.config)


class SemanticIndex(Protocol):
    def search(self, query='', filters=None, kind=None, limit=20): ...


class SQLiteMetadataIndex:
    """Replaceable interface; exact facets + text matching, NOT vector semantics."""
    def __init__(self,app):self.app=app;schema(app)
    def search(self,query='',filters=None,kind=None,limit=20):
        found=[]
        for r in self.app.db.execute('SELECT * FROM semantic_index WHERE environment=? ORDER BY id',(self.app.environment,)):
            if kind and r['kind']!=kind:continue
            d=json.loads(r['data'])
            if any(d.get(k)!=v and not (isinstance(d.get(k),list) and v in d[k]) for k,v in (filters or {}).items()):continue
            if query and query.casefold() not in dump(d).casefold():continue
            found.append({'id':r['id'],'kind':r['kind'],'data':d})
            if len(found)>=min(100,max(1,limit)):break
        return found


def context(app):
    sync(app)
    strategies=[]
    for r in app.db.execute('SELECT * FROM strategy_memory s WHERE environment=? AND version=(SELECT MAX(version) FROM strategy_memory WHERE id=s.id) ORDER BY id',(app.environment,)):
        strategies.append(json.loads(r['data']))
    published=SQLiteMetadataIndex(app).search(kind='content',limit=30)
    history=[];size=0
    for record in published:
        size+=len(dump(record).encode('utf-8'))
        if size>12000:break
        history.append(record)
    return {'evidence_status':'available' if published else 'insufficient_data',
            'environment':app.environment,'history':history,'production_quality':production_context(app),
            'strategy_memory':strategies,'experiments':[json.loads(r[0]) for r in app.db.execute('SELECT data FROM experiments WHERE environment=?',(app.environment,))],
            'note':'Mock evidence is test-only. Testing hypotheses are not established strategy. No causal claim without controlled evidence.'}


def create_experiment(app, hypothesis, dimension, platform, arms, minimum_per_arm=4):
    schema(app)
    if dimension not in EXPERIMENT_DIMENSIONS or platform not in ('douyin','xiaohongshu') or len(arms)!=2 or len(set(arms))!=2 or minimum_per_arm<4:raise ValueError('invalid_experiment_design')
    design={'hypothesis':hypothesis,'dimension':dimension,'platform':platform,'arms':arms,'minimum_per_arm':minimum_per_arm,
            'metric':'saves / declared_denominator','window':'7d','environment':app.environment}
    eid=digest(design)
    with app.db:app.db.execute('INSERT OR IGNORE INTO experiments VALUES(?,?,?)',(eid,app.environment,dump(design|{'id':eid,'created_at':utcnow(),'status':'testing'})))
    return eid


def assign(app,eid,job_id,arm):
    schema(app)
    r=app.db.execute('SELECT * FROM experiments WHERE id=? AND environment=?',(eid,app.environment)).fetchone()
    if not r:raise ValueError('experiment_environment_mismatch')
    d=json.loads(r['data']);j=app.db.execute('SELECT * FROM publish_jobs WHERE id=?',(job_id,)).fetchone()
    if not j or j['environment']!=app.environment or j['platform']!=d['platform'] or j['state']!='scheduled' or arm not in d['arms']:raise ValueError('assignment_must_precede_publication')
    if app.db.execute('SELECT 1 FROM experiment_assignments WHERE job_id=?',(job_id,)).fetchone():raise ValueError('job_already_in_experiment')
    with app.db:app.db.execute('INSERT INTO experiment_assignments VALUES(?,?,?,?)',(eid,job_id,arm,utcnow()))


def evaluate(app,eid):
    schema(app);sync(app)
    row=app.db.execute('SELECT data FROM experiments WHERE id=? AND environment=?',(eid,app.environment)).fetchone()
    if not row:raise ValueError('experiment_environment_mismatch')
    design=json.loads(row[0]);groups={a:[] for a in design['arms']};cohorts=set();excluded=[]
    for a in app.db.execute('SELECT * FROM experiment_assignments WHERE experiment_id=?',(eid,)):
        m=app.db.execute('SELECT data FROM content_memory WHERE id=? AND environment=?',(str(a['job_id']),app.environment)).fetchone()
        if not m:continue
        record=json.loads(m[0]);s=record['snapshots'].get('7d')
        if not s or s['quality']!='on_time':continue
        metric=s['metrics'];den=metric.get('denominator');n=metric.get(den)
        if not n or metric.get('saves') is None:continue
        cohorts.add((metric.get('source'),den,metric.get('definition'),metric.get('traffic_type')))
        groups[a['arm']].append({'job_id':a['job_id'],'window':'7d','rate':metric['saves']/n,'snapshot_hash':digest(s)})
    enough=len(cohorts)==1 and all(len(v)>=design['minimum_per_arm'] for v in groups.values())
    import statistics
    medians={k:statistics.median(x['rate'] for x in v) if v else None for k,v in groups.items()}
    support=[];contra=[]
    if enough:
        control,treatment=design['arms'];baseline=medians[control]
        support=[x for x in groups[treatment] if x['rate']>baseline]
        contra=[x for x in groups[treatment] if x['rate']<=baseline]
    evidence={'groups':groups,'medians':medians,'cohorts':sorted(cohorts,key=str)}
    old=app.db.execute('SELECT data FROM strategy_memory WHERE id=? ORDER BY version DESC LIMIT 1',(eid,)).fetchone()
    old=json.loads(old[0]) if old else None
    signature=digest(evidence)
    if old and old.get('evidence_hash')==signature:return old
    record={'id':eid,'environment':app.environment,'observation':medians,'hypothesis':design['hypothesis'],
            'supporting_evidence':support,'contradicting_evidence':contra,'evidence':evidence,
            'sample_size':sum(len(v) for v in groups.values()),'confidence': 'limited_observational' if enough else 'insufficient_data',
            'evidence_status':'eligible_for_review' if enough else 'insufficient_data','status':'testing',
            'created_at':old['created_at'] if old else utcnow(),'last_validated_at':utcnow(),'version':old['version']+1 if old else 1,
            'evidence_hash':signature,'experiment_id':eid,'reason':'bounded experiment; no automatic causal or permanent strategy claim'}
    with app.db:
        app.db.execute('INSERT INTO strategy_memory VALUES(?,?,?,?)',(eid,record['version'],app.environment,dump(record)))
        app.event('strategy_evidence_updated',{'id':eid,'version':record['version'],'environment':app.environment,'evidence_status':record['evidence_status']})
    return record


def transition(app,eid,status,actor,reason):
    if status not in ('testing','active','rejected','retired') or not actor or not reason:raise ValueError('strategy_transition_requires_reason')
    record=evaluate(app,eid)
    if status=='active' and record['evidence_status']!='eligible_for_review':raise ValueError('insufficient_data')
    record=dict(record,version=record['version']+1,status=status,actor=actor,reason=reason,last_validated_at=utcnow())
    with app.db:
        app.db.execute('INSERT INTO strategy_memory VALUES(?,?,?,?)',(eid,record['version'],app.environment,dump(record)))
        app.event('strategy_transition',{'id':eid,'version':record['version'],'status':status,'actor':actor,'reason':reason})
    return record


def review_all(app):
    sync(app)
    # Evidence-qualified analytics may propose a prospective experiment, never
    # retrofit assignments to yesterday's winners or activate a strategy.
    path=app.root/'analytics_report.json'
    if path.exists():
        report=json.loads(path.read_text(encoding='utf-8'))
        if report.get('environment')==app.environment:
            for c in report.get('comparisons',[]):
                expected='official' if app.environment=='production' else 'mock'
                if c.get('qualified') and c.get('cohort',[None])[0]==expected and c.get('dimension') in EXPERIMENT_DIMENSIONS:
                    eid=create_experiment(app,'检验 '+str(c['group'])+' 是否改善收藏率',c['dimension'],c['platform'],['baseline','candidate'])
                    row=json.loads(app.db.execute('SELECT data FROM experiments WHERE id=?',(eid,)).fetchone()[0])
                    if 'origin_evidence' not in row:
                        row['origin_evidence']={'analytics_hash':digest(report),'comparison':c,'created_at':utcnow()}
                        with app.db:app.db.execute('UPDATE experiments SET data=? WHERE id=?',(dump(row),eid))
    return [evaluate(app,r[0]) for r in app.db.execute('SELECT id FROM experiments WHERE environment=?',(app.environment,)).fetchall()]
