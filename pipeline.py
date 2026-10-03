"""Durable publishing, simulated integrations, review gates and configurable planning."""
from __future__ import annotations
import json
import hashlib
import html
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dataclasses import asdict
from content_os import OS, PLATFORMS, dump, digest, utcnow
from adapters import MockAdapter, OfficialAdapter, OutcomeUnknown, SafeRetry

DEFAULT = {'horizon_days': 14, 'timezone_offset_minutes': 480, 'weekdays': list(range(7)),
           'platform_times': {'douyin': '10:00', 'xiaohongshu': '10:30'},
           'test_schedule': True, 'autonomy': 'human_approval', 'auto_low_risk_mock': True,
           'retry_limit': 3, 'retry_seconds': 60, 'lease_seconds': 120,
           'tick_seconds': 60, 'backup_hours': 24, 'snapshot_grace_hours': 3,
           'human_last_mile': True,
           'minimum_strategy_samples': 8, 'strategy_max_delta': 0.1}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS publish_jobs(id INTEGER PRIMARY KEY,content_id TEXT NOT NULL,platform TEXT NOT NULL,account TEXT NOT NULL,version INTEGER NOT NULL,binding TEXT NOT NULL,environment TEXT NOT NULL,state TEXT NOT NULL,due_at TEXT NOT NULL,idempotency_key TEXT UNIQUE NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,next_attempt TEXT,lease_until TEXT,worker TEXT,external_id TEXT,permalink TEXT,published_at TEXT,error TEXT,UNIQUE(content_id,platform,account),UNIQUE(platform,external_id));
CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,job_id INTEGER NOT NULL,started_at TEXT NOT NULL,finished_at TEXT,outcome TEXT NOT NULL,detail TEXT);
CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY,dedupe_key TEXT UNIQUE NOT NULL,severity TEXT NOT NULL,message TEXT NOT NULL,first_at TEXT NOT NULL,last_at TEXT NOT NULL,count INTEGER NOT NULL DEFAULT 1,ack_at TEXT);
CREATE TABLE IF NOT EXISTS leases(name TEXT PRIMARY KEY,owner TEXT NOT NULL,expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS snapshots(job_id INTEGER NOT NULL,window TEXT NOT NULL,due_at TEXT NOT NULL,collected_at TEXT NOT NULL,data TEXT NOT NULL,quality TEXT NOT NULL,PRIMARY KEY(job_id,window));
CREATE TABLE IF NOT EXISTS strategies(id TEXT PRIMARY KEY,created_at TEXT NOT NULL,environment TEXT NOT NULL,report TEXT NOT NULL,applied INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY,at TEXT NOT NULL,category TEXT NOT NULL,severity TEXT NOT NULL,detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runtime_runs(id INTEGER PRIMARY KEY,started_at TEXT NOT NULL,finished_at TEXT,status TEXT NOT NULL,environment TEXT NOT NULL,error TEXT);
'''


def iso(t): return t.astimezone(timezone.utc).isoformat()
def parse(s):
    t = datetime.fromisoformat(s)
    if t.tzinfo is None: raise ValueError('时间必须包含时区')
    return t.astimezone(timezone.utc)


class Runtime(OS):
    def __init__(self, root):
        super().__init__(root)
        self.db.executescript(SCHEMA)
        if 'integration_verified' not in {r['name'] for r in self.db.execute('PRAGMA table_info(runtime_runs)')}:
            self.db.execute('ALTER TABLE runtime_runs ADD COLUMN integration_verified INTEGER NOT NULL DEFAULT 0')
            self.db.commit()
        self.config_path = self.root / 'config.json'
        if not self.config_path.exists(): self.config_path.write_text(json.dumps(DEFAULT, indent=2), encoding='utf-8')
        self.reload_config()
        self.environment = self.setting('environment') or 'production'
        self.adapter_cache = {}
        self.clock = None
        from learning import schema as learning_schema
        learning_schema(self)

    def reload_config(self):
        self.config = DEFAULT | json.loads(self.config_path.read_text(encoding='utf-8'))
        c = self.config
        if not 7 <= c['horizon_days'] <= 14 or not -720 <= c['timezone_offset_minutes'] <= 840:
            raise ValueError('队列跨度必须为7–14天，时区偏移必须有效')
        if not c['weekdays'] or any(type(x) is not int or x not in range(7) for x in c['weekdays']): raise ValueError('发布星期配置无效')
        for p in PLATFORMS:
            datetime.strptime(c['platform_times'][p], '%H:%M')
        if c['autonomy'] not in ('human_approval', 'low_risk_mock', 'exception_only_mock', 'low_risk', 'exception_only'): raise ValueError('未知自动化等级')
        if not 1 <= c['retry_limit'] <= 10 or c['retry_seconds'] < 1 or c['tick_seconds'] < 1 or c['lease_seconds'] < 1:
            raise ValueError('重试/轮询/租约参数无效')
        if c['minimum_strategy_samples'] < 8 or not 0 < c['strategy_max_delta'] <= 0.1 or c['backup_hours'] < 1:
            raise ValueError('统计或备份安全阈值无效')

    def close(self):
        for a in self.adapter_cache.values():
            if hasattr(a, 'close'): a.close()
        super().close()

    def event(self,kind,data):
        super().event(kind,data)
        if kind=='weekly_slot_updated':
            from learning import sync_production
            sync_production(self)

    def adapter(self, platform):
        if platform not in self.adapter_cache:
            from provider_contract import official_adapter
            self.adapter_cache[platform] = MockAdapter(self.root, platform) if self.environment == 'mock' else official_adapter(self.root,platform)
        return self.adapter_cache[platform]

    def integration_ready(self, platform):
        a=self.account(platform);cap=self.adapter(platform).capabilities()
        return (self.environment=='production' and cap.get('status')=='active_verified'
                and cap.get('publish') is True and cap.get('query') is True
                and a.get('official_publishing_authorized') is True
                and bool(a.get('scope_evidence')) and bool(a.get('required_publish_scopes'))
                and set(a['required_publish_scopes']).issubset(set(a.get('scopes',[]))))

    def evidence(self, cid, platform, rev):
        ev = super().evidence(cid, platform, rev)
        # Usage bookkeeping must not invalidate another platform's approved asset bytes.
        for a in ev['assets']: a['data'].pop('used', None)
        ev['execution_policy'] = {k: self.config[k] for k in ('timezone_offset_minutes', 'weekdays', 'platform_times', 'test_schedule', 'autonomy')}
        ev['environment'] = self.environment
        return ev

    def fixture(self, cid, platform):
        if self.environment != 'mock': return False
        content = self.db.execute('SELECT project_id FROM contents WHERE id=?', (cid,)).fetchone()
        if not content or not content['project_id'].startswith('mock-'): return False
        d = self.latest(cid, platform)['data']
        assets = {r['id']: r['data'] for r in self.rows('assets')}
        return bool(d.get('asset_ids')) and all(a in assets and assets[a].get('origin') == 'generated_test_fixture' and assets[a].get('source_url', '').startswith('mock://') for a in d['asset_ids'])

    def review(self, cid, platform, persist=True, today=None, ignore_job=False):
        r = super().review(cid, platform, False, today or (self.clock.date() if self.clock else None), ignore_job)
        fixture = self.fixture(cid, platform)
        public_test = self.public_test(cid, platform)
        if fixture or public_test:
            # Simulation eligibility is NOT a rights grant and is never ready_to_publish.
            r['hard_blocks'] = [x for x in r['hard_blocks'] if x['code'] not in ('rights', 'platform', 'history')]
            r['rights_result'] = 'public_research_test_not_a_license' if public_test else 'simulation_only_not_a_license'
            if public_test:r['warnings'].append('公开素材仅用于内部 Mock 研究；未判断转载授权，禁止真实发布')
        else:
            r['rights_result'] = r['rights_status']
        if not (fixture or public_test) and not self.integration_ready(platform):
            r['hard_blocks'].append({'code': 'integration', 'detail': 'pending_integration：真实官方连接与权限未接入'})
        content=self.db.execute('SELECT project_id FROM contents WHERE id=?',(cid,)).fetchone()
        project=next(p['data'] for p in self.rows('projects') if p['id']==content['project_id'])
        facts={f['id']:f['data'] for f in self.rows('facts') if f['project_id']==content['project_id']}
        if any(o['fact_id'] not in facts or facts[o['fact_id']].get('value')!=o['text'] for o in project.get('observations',[])):
            r['hard_blocks'].append({'code':'facts','detail':'稿件观察与当前事实值不一致'})
        job = self.db.execute('SELECT state FROM publish_jobs WHERE content_id=? AND platform=?', (cid, platform)).fetchone()
        if job and not ignore_job: r['hard_blocks'].append({'code': 'job', 'detail': '已有持久发布任务：'+job['state']})
        # Near duplicates are conservative review blocks, not automatic copyright findings.
        ids = self.latest(cid, platform)['data']['asset_ids']
        selected = [a['data'] for a in self.rows('assets') if a['id'] in ids]
        from public_assets import canonical
        restrictions=self.setting('source_restrictions') or {}
        if (canonical(project.get('source','')) in restrictions or
            any(a.get('usage_restriction') in ('explicit_prohibition','paid_license_required','takedown') or
                canonical(a.get('source_page',a.get('source_url',''))) in restrictions for a in selected)):
            r['hard_blocks'].append({'code':'source_restriction','detail':'来源明确限制使用或收到删除要求'})
        for h in self.rows('history'):
            if h['platform'] != platform: continue
            for a in selected:
                for old in h['data'].get('perceptual_hashes', []):
                    if a.get('dhash') and old and (int(a['dhash'], 16) ^ int(old, 16)).bit_count() <= 3:
                        r['hard_blocks'].append({'code': 'duplicate', 'detail': '图像近似重复，需核查：'+h['id']})
        codes = {x['code'] for x in r['hard_blocks']}
        if self.environment=='production' and self.config.get('ai_enabled'):
            from ai_decision import decision_valid
            if not decision_valid(self,cid,platform):
                r['hard_blocks'].append({'code':'ai_review','detail':'缺少与当前稿件及事实对应的真实AI独立审核'})
                codes.add('ai_review')
        r['status'] = ('blocked' if codes-{'approval'} else
                       'rights_pending' if self.environment=='production' and r['rights_status']=='rights_pending' else
                       'needs_approval' if codes else
                       'ready_for_mock' if fixture or public_test else
                       'rights_pending' if r['rights_status'] == 'rights_pending' else 'ready_to_publish')
        if persist:
            with self.db:
                self.db.execute('INSERT INTO reviews(content_id,platform,version,data,created_at) VALUES(?,?,?,?,?)', (cid, platform, r['version'], dump(r), utcnow()))
                self.event('runtime_review', r)
        return r

    def public_test(self, cid, platform):
        if self.environment!='mock' or self.config.get('public_source_test_mode') is not True:return False
        d=self.latest(cid,platform)['data'];ids=d.get('asset_ids',[])
        assets={a['id']:a['data'] for a in self.rows('assets')}
        return bool(ids) and all(a in assets and assets[a].get('public_status')=='public_source'
            and assets[a].get('source_url','').startswith('https://') for a in ids)

    def notify(self, key, severity, message, now=None):
        now = iso(now or datetime.now(timezone.utc))
        with self.db:
            self.db.execute('INSERT INTO notices(dedupe_key,severity,message,first_at,last_at) VALUES(?,?,?,?,?) ON CONFLICT(dedupe_key) DO UPDATE SET last_at=excluded.last_at,count=count+1,ack_at=CASE WHEN message<>excluded.message THEN NULL ELSE ack_at END,message=excluded.message', (key, severity, message, now, now))

    def select_assets(self, pid, platform):
        rows = [a for a in self.rows('assets') if a['project_id'] == pid and a['data'].get('public_status') == 'public_source']
        used = {x for h in self.rows('history') if h['platform'] == platform for x in h['data'].get('asset_hashes', [])}
        seen, chosen = set(), []
        for a in sorted(rows, key=lambda a: (-a['data'].get('quality_score', 0), a['data'].get('order', 99), a['id'])):
            sha = a['data']['sha256']
            if sha in seen or sha in used: continue
            seen.add(sha); chosen.append(a)
        chosen.sort(key=lambda a: (a['data'].get('order', 99), a['id']))
        from image_policy import assess
        return assess(self,chosen,pid)['accepted_ids'][:14]

    def generate(self, project_id, content_id=None):
        row = next(r for r in self.rows('projects') if r['id'] == project_id)
        p = row['data']
        if not p.get('template') and p.get('observations'):
            facts = {f['id']: f['data'] for f in self.rows('facts') if f['project_id'] == project_id}
            obs = p['observations']
            if any(x['fact_id'] not in facts or not facts[x['fact_id']].get('verified') or facts[x['fact_id']].get('value') != x['text'] for x in obs):
                self.notify('facts:'+project_id, 'error', '项目观察缺乏已核验事实，停止生成：'+project_id)
                return None
            ids = self.select_assets(project_id, PLATFORMS[0])
            if not ids: return None
            templates = {}
            for platform in PLATFORMS:
                body = '关于空间与视线的关系。\n' + '\n'.join(x['text'] for x in obs[:2]) if platform == 'douyin' else '这组空间可以从以下细节阅读。\n\n' + '\n\n'.join(f'{i+1}. {x["text"]}' for i,x in enumerate(obs))
                templates[platform] = {'rule_version': self.setting('active_rule'), 'title': p['title'], 'body': body,
                    'attribution': p['attribution'], 'source_url': p['source'], 'hashtags': ['建筑','室内设计','空间美学','设计','装修'],
                    'asset_ids': ids, 'cover_asset': ids[0], 'fact_ids': [x['fact_id'] for x in obs],
                    'platform': platform, 'generation_mode': 'verified_observation_composition'}
            p['template'] = templates
            with self.db:
                self.db.execute('UPDATE projects SET data=? WHERE id=?', (dump(p), project_id))
                self.event('templates_composed', {'project_id': project_id, 'basis': 'verified_observations'})
        templates = p.get('template') or {}
        canonical = templates.get(PLATFORMS[0], {})
        ids = canonical.get('asset_ids')
        if ids and canonical.get('cover_asset') in ids:
            changed = False
            for platform, draft in templates.items():
                if platform == PLATFORMS[0] or draft.get('platform_visual_override'):
                    continue
                for key, value in (('asset_ids', ids), ('cover_asset', canonical['cover_asset']), ('image_order', ids)):
                    if draft.get(key) != value:
                        draft[key] = value
                        changed = True
            if changed:
                with self.db:
                    self.db.execute('UPDATE projects SET data=? WHERE id=?', (dump(p), project_id))
        cid=super().generate(project_id,content_id)
        if cid and self.environment=='mock' and p.get('public_collection'):
            for platform,payload in p['template'].items():self.add_revision(cid,platform,payload)
        return cid

    def plan(self, start=None, horizon=None):
        tz = timezone(timedelta(minutes=self.config['timezone_offset_minutes']))
        start = start or (self.clock or datetime.now(timezone.utc)).astimezone(tz).date()
        horizon = horizon or self.config['horizon_days']
        weights = self.setting('strategy_weights') or {}
        candidates = []
        for p in self.rows('projects'):
            cid = self.generate(p['id'])
            if not cid: continue
            if any(h['data'].get('project_id') == p['id'] for h in self.rows('history')): continue
            if self.db.execute('SELECT 1 FROM publish_jobs WHERE content_id=?', (cid,)).fetchone(): continue
            if self.db.execute('SELECT 1 FROM queue WHERE content_id=? AND day>=?', (cid, start.isoformat())).fetchone(): continue
            rs = [self.review(cid, pl, False) for pl in PLATFORMS]
            if any(b['code'] in ('image_count','image_quality') for r in rs for b in r['hard_blocks']):continue
            family = p['data'].get('topic_family', p['data']['topic'])
            recent = sum(h['data'].get('topic_family',h['data'].get('topic')) == family for h in self.rows('history'))
            score = p['data'].get('editorial_score',50) - recent*4 + weights.get(family,0)*10 + min(20,(self.setting('ai_candidate_priority') or {}).get(p['id'],0))
            candidates.append((score,cid,p['data']['topic']))
        candidates.sort(key=lambda x:(-x[0],x[1]))
        directions = self.setting('topic_directions')
        with self.db:
            for i in range(horizon):
                d=start+timedelta(days=i); day=d.isoformat()
                old=self.db.execute('SELECT * FROM queue WHERE day=?',(day,)).fetchone()
                if d.weekday() not in self.config['weekdays']:
                    self.db.execute('INSERT INTO queue VALUES(?,NULL,?,?) ON CONFLICT(day) DO UPDATE SET content_id=NULL,topic=excluded.topic,reason=excluded.reason',(day,'休息日','配置为不发布；旧任务另行核验'))
                    continue
                if old and old['content_id']:
                    prior=[self.review(old['content_id'],pl,False) for pl in PLATFORMS]
                    if not any(b['code'] in ('image_count','image_quality') for r in prior for b in r['hard_blocks']):continue
                if candidates:
                    score,cid,topic=candidates.pop(0); reason=f'库存/权利/历史排序={score:.1f}；仅测试计划'
                else: cid,topic,reason=None,directions[i%len(directions)],'needs_assets：不虚构素材或授权'
                self.db.execute('INSERT INTO queue VALUES(?,?,?,?) ON CONFLICT(day) DO UPDATE SET content_id=excluded.content_id,topic=excluded.topic,reason=excluded.reason',(day,cid,topic,reason))
            self.event('rolling_plan',{'start':start.isoformat(),'horizon':horizon,'environment':self.environment})

    def due(self, day, platform):
        tz=timezone(timedelta(minutes=self.config['timezone_offset_minutes']))
        return datetime.fromisoformat(day+'T'+self.config['platform_times'][platform]).replace(tzinfo=tz).astimezone(timezone.utc)

    def enqueue(self, cid, platform, due):
        if due.tzinfo is None: raise ValueError('排期必须带时区')
        try:
            self.db.execute('BEGIN IMMEDIATE')
            existing=self.db.execute('SELECT id FROM publish_jobs WHERE content_id=? AND platform=? AND account=?',(cid,platform,self.account(platform)['handle'])).fetchone()
            if existing: self.db.commit();return existing['id']
            r=self.review(cid,platform,False)
            if r['status'] not in ('ready_for_mock','ready_to_publish'): raise ValueError('审核未通过：'+r['status'])
            env=self.environment; account=self.account(platform)['handle']
            key=digest([env,account,cid,platform])
            # In production without official platform APIs, keep the package in the
            # human last-mile queue. It is ready for manual posting and must never
            # enter submitting or pretend to have a platform receipt.
            state = 'ready_to_publish' if env == 'production' and self.config.get('human_last_mile', True) else 'scheduled'
            cur=self.db.execute('INSERT INTO publish_jobs(content_id,platform,account,version,binding,environment,state,due_at,idempotency_key) VALUES(?,?,?,?,?,?,?,?,?)',(cid,platform,account,r['version'],r['binding'],env,state,iso(due),key))
            self.event('publish_enqueued',{'id':cur.lastrowid,'environment':env,'due_at':iso(due),'version':r['version']})
            self.db.commit();return cur.lastrowid
        except Exception:self.db.rollback();raise

    def prepare(self, now):
        self.clock=now
        if self.setting('paused'): return
        self.plan()
        for q in self.db.execute('SELECT * FROM queue WHERE content_id IS NOT NULL').fetchall():
            for platform in PLATFORMS:
                if self.db.execute('SELECT 1 FROM publish_jobs WHERE content_id=? AND platform=?',(q['content_id'],platform)).fetchone(): continue
                r=self.review(q['content_id'],platform,False)
                folder=self.root/'packages'/f'{q["content_id"]}_{platform}_v{r["version"]}_{r["binding"][:10]}'
                if not (folder/'manifest.json').exists():self.package(q['content_id'],platform)
                project=self.db.execute('SELECT project_id FROM contents WHERE id=?',(q['content_id'],)).fetchone()['project_id']
                p=next(x['data'] for x in self.rows('projects') if x['id']==project)
                eligible=self.auto_approval_allowed(q['content_id'],platform,p)
                if eligible and r['status']=='needs_approval': r=self.approve(q['content_id'],platform,'MOCK_POLICY_APPROVAL_NOT_HUMAN' if self.environment=='mock' else 'AUTHORIZED_LOW_RISK_POLICY')
                if r['status'] in ('ready_for_mock','ready_to_publish'): self.enqueue(q['content_id'],platform,self.due(q['day'],platform))
                elif r['status']=='blocked_rights': self.notify('rights:'+project,'blocker','第三方素材仍 blocked_rights：'+project,now)
        # Missing official APIs is an expected operating mode: packages remain
        # ready_to_publish for the operator's final action.

    def auto_approval_allowed(self,cid,platform,project):
        if project.get('risk','high')!='low':return False
        mode=self.config['autonomy']
        if self.environment=='mock':
            return (self.fixture(cid,platform) or self.public_test(cid,platform)) and self.config['auto_low_risk_mock'] and mode in ('low_risk_mock','exception_only_mock')
        policy=self.setting('autonomy_authorization') or {}
        if not self.integration_ready(platform) or not policy.get('evidence') or not policy.get('verified_by'):return False
        if mode=='exception_only':
            from operations import readiness
            return readiness(self)['stage3_allowed']
        if mode=='low_risk':
            supervised=self.db.execute('SELECT COUNT(*) FROM publish_jobs j WHERE environment="production" AND state="published" AND EXISTS(SELECT 1 FROM approvals a WHERE a.content_id=j.content_id AND a.platform=j.platform AND a.version=j.version AND a.actor NOT LIKE "%POLICY%")').fetchone()[0]
            safety=self.setting('safety_attestation') or {}
            return supervised>=20 and bool(safety.get('verified_by') and safety.get('evidence')) and all(safety.get(k)==0 for k in ('duplicate_publications','major_fact_errors','unlicensed_publications'))
        return False

    def state(self, job_id, target, now, error=None, **fields):
        allowed={'ready_to_publish':{'scheduled','cancelled','blocked'},'scheduled':{'submitting','cancelled','blocked'},'retry_wait':{'submitting','cancelled','blocked'},'submitting':{'unknown','retry_wait','failed','platform_review','published','rejected'},'unknown':{'unknown','retry_wait','failed','platform_review','published','rejected'},'platform_review':{'unknown','platform_review','published','rejected'},'blocked':set(),'failed':set(),'rejected':set(),'published':set(),'cancelled':set()}
        if not set(fields).issubset({'external_id','permalink','published_at','next_attempt','lease_until','worker'}): raise ValueError('字段无效')
        with self.db:
            job=self.db.execute('SELECT * FROM publish_jobs WHERE id=?',(job_id,)).fetchone()
            if not job or target not in allowed[job['state']]: raise ValueError('非法发布状态迁移')
            self.db.execute('UPDATE publish_jobs SET state=?,error=?'+''.join(','+k+'=?' for k in fields)+' WHERE id=?',(target,error,*fields.values(),job_id))
            self.event('publish_transition',{'job_id':job_id,'from':job['state'],'to':target,'at':iso(now),'error':error})

    def receipt(self, job, receipt, now):
        if receipt.state not in ('published','platform_review','rejected'): raise OutcomeUnknown('回执状态未知')
        if not receipt.external_id or (job['environment']=='mock' and not receipt.url.startswith('mock://'+job['platform']+'/')):raise OutcomeUnknown('回执来源不匹配')
        if receipt.state=='published' and (not receipt.published_at or parse(receipt.published_at)>now):raise OutcomeUnknown('发布时间无效')
        if receipt.state=='published' and job['environment']=='production':self.validate_receipt(job['platform'],receipt.external_id,receipt.url,receipt.published_at)
        data=None
        if receipt.state=='published':
            rev=self.latest(job['content_id'],job['platform'])['data']
            content=self.db.execute('SELECT * FROM contents WHERE id=?',(job['content_id'],)).fetchone()
            p=next(x['data'] for x in self.rows('projects') if x['id']==content['project_id'])
            assets=[a['data'] for a in self.rows('assets') if a['id'] in rev['asset_ids']]
            data={'title':rev['title'],'topic':content['topic'],'topic_family':p.get('topic_family',content['topic']),'project_id':content['project_id'],'asset_hashes':[a['sha256'] for a in assets],'perceptual_hashes':[a.get('dhash') for a in assets],'cover_asset':rev['cover_asset'],'cover_type':p.get('cover_type','overall'),'asset_type': 'mock_diagram' if job['environment']=='mock' else 'render','format':'image_album','published_at':receipt.published_at,'external_id':receipt.external_id,'permalink':receipt.url,'source':job['environment']}
        with self.db:
            if data:self.db.execute('INSERT OR IGNORE INTO history VALUES(?,?,?)',('runtime-'+str(job['id']),job['platform'],dump(data)))
            self.state(job['id'],receipt.state,now,external_id=receipt.external_id,permalink=receipt.url,published_at=receipt.published_at,lease_until=None,worker=None)
        if receipt.state=='rejected': self.notify('rejected:'+str(job['id']),'error','平台拒绝任务 '+str(job['id']),now)
        if receipt.state=='published':
            from learning import sync
            sync(self)

    def retry(self, job, now, error):
        current=self.db.execute('SELECT * FROM publish_jobs WHERE id=?',(job['id'],)).fetchone()
        target='failed' if current['attempts']>=self.config['retry_limit'] else 'retry_wait'
        self.state(job['id'],target,now,error,lease_until=None,worker=None,next_attempt=iso(now+timedelta(seconds=self.config['retry_seconds']*2**max(0,current['attempts']-1))))
        self.notify('retry:'+str(job['id']),'error' if target=='failed' else 'warning',error,now)

    def reconcile(self, now):
        for j in self.db.execute('SELECT * FROM publish_jobs WHERE state="submitting" AND lease_until<=?',(iso(now),)).fetchall():
            self.state(j['id'],'unknown',now,'执行者租约过期；先核对回执')
            with self.db:self.db.execute('UPDATE attempts SET finished_at=?,outcome="recovered_unknown" WHERE job_id=? AND finished_at IS NULL',(iso(now),j['id']))
        for j in self.db.execute('SELECT * FROM publish_jobs WHERE state IN ("unknown","platform_review")').fetchall():
            try:
                receipt=self.adapter(j['platform']).lookup(j['idempotency_key'],iso(now))
                if receipt: self.receipt(j,receipt,now)
                elif j['state']=='unknown' and self.adapter(j['platform']).supports_idempotency:
                    self.retry(j,now,'Mock 已确认任务不存在；使用原幂等键重试')
                else: self.notify('unknown:'+str(j['id']),'error','查询未确认结果；禁止重发',now)
            except Exception as e:self.notify('unknown:'+str(j['id']),'error',str(e),now)

    def publish_due(self, now):
        if self.environment=='production' and self.config.get('human_last_mile', True):
            return
        if self.environment=='production' and self.config.get('publishing_disabled',True):
            return
        self.clock=now
        if self.setting('paused'): return
        self.reconcile(now)
        for row in self.db.execute('SELECT * FROM publish_jobs WHERE state IN ("scheduled","retry_wait") AND due_at<=? AND (next_attempt IS NULL OR next_attempt<=?) ORDER BY due_at',(iso(now),iso(now))).fetchall():
            if self.setting('paused'): break
            try:
                self.db.execute('BEGIN IMMEDIATE')
                j=self.db.execute('SELECT * FROM publish_jobs WHERE id=?',(row['id'],)).fetchone()
                if j['state'] not in ('scheduled','retry_wait'):self.db.rollback();continue
                r=self.review(j['content_id'],j['platform'],False,ignore_job=True)
                if r['binding']!=j['binding'] or r['status'] not in ('ready_for_mock','ready_to_publish'):
                    self.db.execute('UPDATE publish_jobs SET state="blocked",error=? WHERE id=?',('版本/证据/审批失效',j['id']))
                    self.event('dispatch_blocked',{'job_id':j['id'],'review':r});self.db.commit();continue
                if self.environment!='mock' and not self.integration_ready(j['platform']):
                    self.db.rollback();self.notify('pending_integration','blocker','真实发布连接待接入',now);continue
                worker=uuid.uuid4().hex
                self.db.execute('UPDATE publish_jobs SET state="submitting",attempts=attempts+1,lease_until=?,worker=? WHERE id=?',(iso(now+timedelta(seconds=self.config['lease_seconds'])),worker,j['id']))
                attempt=self.db.execute('INSERT INTO attempts(job_id,started_at,outcome) VALUES(?,?,?)',(j['id'],iso(now),'started')).lastrowid
                self.event('submit_started',{'job_id':j['id'],'worker':worker,'at':iso(now)})
                self.db.commit()
                payload={'environment':self.environment,'asset_origin':'generated_test_fixture' if self.environment=='mock' else 'rights_checked_asset','content':self.latest(j['content_id'],j['platform'])['data'],'binding':j['binding']}
                try:
                    receipt=self.adapter(j['platform']).submit(j['idempotency_key'],payload,iso(now));self.receipt(j,receipt,now);outcome=receipt.state
                except SafeRetry as e:self.retry(j,now,str(e));outcome='confirmed_not_accepted'
                except Exception as e:
                    self.state(j['id'],'unknown',now,str(e),lease_until=None,worker=None);self.notify('unknown:'+str(j['id']),'error',str(e),now);outcome='unknown'
                with self.db:self.db.execute('UPDATE attempts SET finished_at=?,outcome=? WHERE id=?',(iso(now),outcome,attempt))
            except Exception:
                self.db.rollback();raise

    def cancel(self, job_id, now):
        self.state(job_id,'cancelled',now,'人工取消本地未提交计划')

    def dashboard(self):
        rows=[]
        for q in self.db.execute('SELECT * FROM queue ORDER BY day DESC LIMIT ?', (self.config['horizon_days'],)).fetchall()[::-1]:
            status='needs_assets' if not q['content_id'] else ' / '.join(p+': '+self.review(q['content_id'],p,False)['status'] for p in PLATFORMS)
            rows.append('<tr>'+''.join('<td>'+html.escape(str(x or ''))+'</td>' for x in (q['day'],q['topic'],status))+'</tr>')
        jobs=[dict(x) for x in self.db.execute('SELECT state,COUNT(*) count FROM publish_jobs GROUP BY state')]
        notes=[dict(x) for x in self.db.execute('SELECT * FROM notices WHERE ack_at IS NULL ORDER BY id DESC LIMIT 30')]
        page='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>美华建设 · 今日待处理</title><style>body{font:16px/1.7 system-ui;background:#f6f4ef;color:#25322d;max-width:1100px;margin:40px auto;padding:20px}table{border-collapse:collapse;background:white;width:100%}td,th{padding:12px;border-bottom:1px solid #ddd;text-align:left}aside{padding:20px;background:#e2e9e1}a{color:#295b48}</style>'
        label='Mock 测试环境' if self.environment=='mock' else '真实资料库（发布待接入）'
        page+=f'<h1>美华建设 · 今日待处理</h1><aside>环境：<b>{label}</b>｜状态：{"已暂停" if self.setting("paused") else "可运行"}<br>Mock 记录不代表真实发布、授权或账号表现。更新：{html.escape(utcnow())}</aside>'
        page+='<p><a href="README.md">使用说明</a> · <a href="analytics_report.json">复盘记录</a> · <a href="status.json">系统状态</a></p><h2>待处理异常</h2><ul>'+''.join('<li>'+html.escape(n['severity']+'：'+n['message'])+'</li>' for n in notes)+'</ul>'
        summary='；'.join(('模拟' if self.environment=='mock' else '')+{'published':'已发布','scheduled':'已排期','unknown':'待对账','retry_wait':'等待重试','blocked':'已阻断'}.get(j['state'],j['state'])+' '+str(j['count'])+' 条' for j in jobs) or '暂无发布任务'
        page+='<h2>发布队列</h2><p>'+html.escape(summary)+'</p><h2>未来内容计划</h2><table><tr><th>计划日</th><th>母题</th><th>审核状态</th></tr>'+''.join(rows)+'</table><p>更新、暂停、Mock 演示使用同目录启动文件。真实发布 Adapter 均 pending_integration。</p></html>'
        (self.root/'今日待处理.html').write_text(page,encoding='utf-8')
        status={'environment':self.environment,'paused':self.setting('paused'),'jobs':jobs,'open_notices':len(notes),'snapshots':self.db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0],'integration':{p:OfficialAdapter(p).capabilities() for p in PLATFORMS},'updated_at':utcnow()}
        (self.root/'status.json').write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding='utf-8')
        (self.root/'notifications.json').write_text(json.dumps(notes,ensure_ascii=False,indent=2),encoding='utf-8')
        return status
