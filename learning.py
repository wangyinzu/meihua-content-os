"""Evidence-bound, environment-scoped memory. No model can activate a strategy."""
import json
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


def sync(app):
    """Only confirmed receipts populate memory; unknown fields stay null."""
    schema(app)
    projects={p['id']:p['data'] for p in app.rows('projects')}
    assets={a['id']:a['data'] for a in app.rows('assets')}
    with app.db:
        for job in app.db.execute('SELECT * FROM publish_jobs WHERE state="published" AND environment=?',(app.environment,)).fetchall():
            history=app.db.execute('SELECT data FROM history WHERE id=?',('runtime-'+str(job['id']),)).fetchone()
            if not history or not job['permalink'] or not job['published_at']:continue
            h=json.loads(history[0])
            if h.get('source')!=app.environment:continue
            if app.environment=='production' and (job['permalink'].startswith('mock:') or h.get('asset_type')=='mock_diagram'):continue
            rev=app.db.execute('SELECT 1 FROM revisions WHERE content_id=? AND platform=? AND version=?',(job['content_id'],job['platform'],job['version'])).fetchone()
            if not rev:continue
            draft=app.latest(job['content_id'],job['platform'])['data'];project=projects.get(h.get('project_id'),{})
            if app.environment=='production' and (project.get('test_only') or any(assets.get(a,{}).get('origin')=='generated_test_fixture' for a in draft.get('asset_ids',[]))):continue
            record={k:project.get(k) for k in DIMENSIONS}
            record.update(id=str(job['id']),content_id=job['content_id'],external_id=job['external_id'],
                          project_id=h.get('project_id'),platform=job['platform'],published_at=job['published_at'],
                          title=draft['title'],body=draft['body'],topic=h.get('topic'),image_count=len(draft['asset_ids']),
                          image_order=draft['asset_ids'],cover_asset=draft['cover_asset'],
                          cover_features=assets.get(draft['cover_asset'],{}).get('visual_features'),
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
    return {'evidence_status':'available' if app.db.execute('SELECT 1 FROM content_memory WHERE environment=?',(app.environment,)).fetchone() else 'insufficient_data',
            'environment':app.environment,'history':SQLiteMetadataIndex(app).search(kind='content',limit=30),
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
