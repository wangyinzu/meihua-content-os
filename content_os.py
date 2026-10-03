"""Meihua Content OS: local, fail-closed editorial workflow. No network publisher."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PLATFORMS = ('douyin', 'xiaohongshu')


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def utcnow():
    return datetime.now(timezone.utc).isoformat()


SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts(platform TEXT PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rules(version TEXT PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS facts(id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS assets(id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS licenses(id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS publish_rights_approvals(project_id TEXT NOT NULL,platform TEXT NOT NULL,binding TEXT NOT NULL,owner TEXT NOT NULL,evidence_ref TEXT NOT NULL,rationale TEXT NOT NULL,approved_at TEXT NOT NULL,PRIMARY KEY(project_id,platform));
CREATE TABLE IF NOT EXISTS history(id TEXT PRIMARY KEY,platform TEXT NOT NULL,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS contents(id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),topic TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS content_visual_packages(content_id TEXT PRIMARY KEY REFERENCES contents(id),data TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS revisions(content_id TEXT REFERENCES contents(id),platform TEXT NOT NULL,version INTEGER NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(content_id,platform,version));
CREATE TRIGGER IF NOT EXISTS immutable_revision_update BEFORE UPDATE ON revisions BEGIN SELECT RAISE(ABORT,'revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_revision_delete BEFORE DELETE ON revisions BEGIN SELECT RAISE(ABORT,'revisions are immutable'); END;
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY,content_id TEXT NOT NULL,platform TEXT NOT NULL,version INTEGER NOT NULL,binding TEXT NOT NULL,actor TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY,content_id TEXT NOT NULL,platform TEXT NOT NULL,version INTEGER NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS queue(day TEXT PRIMARY KEY,content_id TEXT REFERENCES contents(id),topic TEXT NOT NULL,reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY,content_id TEXT NOT NULL,platform TEXT NOT NULL,version INTEGER NOT NULL,binding TEXT NOT NULL,state TEXT NOT NULL,external_id TEXT,permalink TEXT,published_at TEXT,UNIQUE(content_id,platform),UNIQUE(platform,external_id));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,created_at TEXT NOT NULL,kind TEXT NOT NULL,data TEXT NOT NULL,previous_hash TEXT NOT NULL,hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS immutable_event_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'events are append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_event_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'events are append only'); END;
'''


class OS:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / 'content.sqlite', timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.execute('PRAGMA busy_timeout=10000')

    def close(self):
        self.db.close()

    def event(self, kind, data):
        if not self.db.in_transaction:
            self.db.execute('BEGIN IMMEDIATE')
        row = self.db.execute('SELECT hash FROM events ORDER BY id DESC LIMIT 1').fetchone()
        prev = row['hash'] if row else ''
        stamp, payload = utcnow(), dump(data)
        hashed = digest([stamp, kind, payload, prev])
        self.db.execute('INSERT INTO events(created_at,kind,data,previous_hash,hash) VALUES(?,?,?,?,?)', (stamp, kind, payload, prev, hashed))

    def setting(self, key):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return json.loads(row['value']) if row else None

    def rows(self, table):
        if table not in {'accounts', 'rules', 'projects', 'facts', 'assets', 'licenses', 'history'}:
            raise ValueError('unsupported table')
        return [dict(r) | {'data': json.loads(r['data'])} for r in self.db.execute(f'SELECT * FROM {table}')]

    def account(self, platform):
        return next(r['data'] for r in self.rows('accounts') if r['platform'] == platform)

    def seed(self, seed_path):
        seed = json.loads(Path(seed_path).read_text(encoding='utf-8'))
        with self.db:
            if self.setting('initialized'):
                return
            for key, val in seed['settings'].items():
                self.db.execute('INSERT INTO settings VALUES(?,?)', (key, dump(val)))
            for platform, val in seed['accounts'].items():
                self.db.execute('INSERT INTO accounts VALUES(?,?)', (platform, dump(val)))
            self.db.execute('INSERT INTO rules VALUES(?,?)', (seed['bible']['version'], dump(seed['bible'])))
            for table in ('projects', 'facts', 'assets', 'licenses', 'history'):
                for row in seed[table]:
                    if table == 'projects':
                        self.db.execute('INSERT INTO projects VALUES(?,?)', (row['id'], dump(row['data'])))
                    elif table == 'history':
                        self.db.execute('INSERT INTO history VALUES(?,?,?)', (row['id'], row['platform'], dump(row['data'])))
                    else:
                        self.db.execute(f'INSERT INTO {table} VALUES(?,?,?)', (row['id'], row['project_id'], dump(row['data'])))
            self.db.execute('INSERT INTO settings VALUES(?,?)', ('initialized', 'true'))
            self.event('initialized', {'seed_sha256': hashlib.sha256(Path(seed_path).read_bytes()).hexdigest()})

    def latest(self, cid, platform):
        row = self.db.execute('SELECT * FROM revisions WHERE content_id=? AND platform=? ORDER BY version DESC LIMIT 1', (cid, platform)).fetchone()
        if not row:
            raise ValueError('content version missing')
        data=json.loads(row['data'])
        package=self.visual_package(cid)
        if package:
            visual=package.get('platform_overrides',{}).get(platform,package)
            data.update({k:visual[k] for k in ('asset_ids','image_order','cover_asset') if k in visual})
            if platform in package.get('platform_overrides',{}):data['platform_visual_override']=True
        return dict(row) | {'data': data}

    def visual_package(self, cid):
        row=self.db.execute('SELECT data FROM content_visual_packages WHERE content_id=?',(cid,)).fetchone()
        if row:return json.loads(row['data'])
        # Older databases stored the same visual fields in each platform revision.
        rows={r['platform']:json.loads(r['data']) for r in self.db.execute(
            'SELECT r.platform,r.data FROM revisions r JOIN (SELECT platform,MAX(version) version FROM revisions WHERE content_id=? GROUP BY platform) latest ON latest.platform=r.platform AND latest.version=r.version WHERE r.content_id=?',(cid,cid))}
        base=rows.get('douyin') or rows.get('xiaohongshu')
        if not base or not base.get('asset_ids') or not base.get('cover_asset'):return None
        package={k:base[k] for k in ('asset_ids','image_order','cover_asset') if k in base}
        package.setdefault('image_order',package['asset_ids'])
        overrides={}
        for platform,draft in rows.items():
            override=draft.get('platform_visual_override')
            if override is True and draft.get('asset_ids') and draft.get('cover_asset'):
                overrides[platform]={k:draft[k] for k in ('asset_ids','image_order','cover_asset') if k in draft}
            elif isinstance(override,dict) and override.get('asset_ids') and override.get('cover_asset'):
                overrides[platform]={k:override[k] for k in ('asset_ids','image_order','cover_asset') if k in override}
                overrides[platform].setdefault('image_order',overrides[platform]['asset_ids'])
        return package|{'platform_overrides':overrides}

    def finalize_visual_package(self, cid, package):
        current=self.visual_package(cid)
        ids=package.get('asset_ids')
        order=package.get('image_order') or ids
        if (not current or not isinstance(ids,list) or not ids or len(ids)!=len(set(ids))
                or not isinstance(order,list) or len(order)!=len(ids) or set(order)!=set(ids)
                or package.get('cover_asset') not in ids
                or not set(ids).issubset(current.get('asset_ids',[]))):
            raise ValueError('invalid_final_visual_package')
        package={**package,'image_order':order}
        with self.db:
            self.db.execute('INSERT INTO content_visual_packages VALUES(?,?,?) ON CONFLICT(content_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at',(cid,dump(package),utcnow()))

    def add_revision(self, cid, platform, payload):
        if platform not in PLATFORMS:
            raise ValueError('unknown platform')
        payload=dict(payload)
        override=payload.pop('platform_visual_override',None)
        ids=payload.get('asset_ids')
        incoming={'asset_ids':ids,'image_order':payload.get('image_order') or ids,'cover_asset':payload.get('cover_asset')} if isinstance(ids,list) and ids and payload.get('cover_asset') in ids else None
        package=self.visual_package(cid)
        if not package and incoming:
            package={**incoming,'platform_overrides':{}}
        elif package and incoming:
            candidate=override if isinstance(override,dict) else incoming
            candidate={**candidate,'image_order':candidate.get('image_order') or candidate.get('asset_ids')}
            base={k:package.get(k) for k in ('asset_ids','image_order','cover_asset')}
            current=package.get('platform_overrides',{}).get(platform,base)
            current={**current,'image_order':current.get('image_order') or current.get('asset_ids')}
            if override:
                if candidate!=base:package.setdefault('platform_overrides',{})[platform]=candidate
            elif candidate!={k:current.get(k) for k in ('asset_ids','image_order','cover_asset')}:
                raise ValueError('shared_visual_package_mismatch')
        if package and incoming:
            for key in ('asset_ids','image_order','cover_asset'):payload.pop(key,None)
        with self.db:
            if package and incoming:
                self.db.execute('INSERT INTO content_visual_packages VALUES(?,?,?) ON CONFLICT(content_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at',(cid,dump(package),utcnow()))
            old = self.db.execute('SELECT * FROM revisions WHERE content_id=? AND platform=? ORDER BY version DESC LIMIT 1', (cid, platform)).fetchone()
            if old and old['data'] == dump(payload):
                return old['version']
            ver = old['version'] + 1 if old else 1
            self.db.execute('INSERT INTO revisions VALUES(?,?,?,?,?)', (cid, platform, ver, dump(payload), utcnow()))
            self.event('revision_created', {'content_id': cid, 'platform': platform, 'version': ver})
            return ver

    def generate(self, project_id, content_id=None):
        project = next(r['data'] for r in self.rows('projects') if r['id'] == project_id)
        if not project.get('template'):
            return None
        cid = content_id or 'MH-' + project_id.upper()
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO contents VALUES(?,?,?)', (cid, project_id, project['topic']))
        for platform in PLATFORMS:
            if not self.db.execute('SELECT 1 FROM revisions WHERE content_id=? AND platform=?', (cid, platform)).fetchone():
                self.add_revision(cid, platform, project['template'][platform])
        return cid

    def evidence(self, cid, platform, rev):
        content = dict(self.db.execute('SELECT * FROM contents WHERE id=?', (cid,)).fetchone())
        pid = content['project_id']
        ids = rev['data'].get('asset_ids', [])
        assets = [r for r in self.rows('assets') if r['id'] in ids]
        actual_hashes = {}
        for a in assets:
            p = self.root / a['data']['path']
            actual_hashes[a['id']] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        licenses = [r for r in self.rows('licenses') if r['project_id'] == pid]
        license_files = {}
        for lic in licenses:
            p = self.root / (lic['data'].get('evidence_file') or '__missing__')
            license_files[lic['id']] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        return {'content': content, 'revision': rev, 'account': self.account(platform),
                'rule': next((r for r in self.rows('rules') if r['version'] == self.setting('active_rule')), None),
                'assets': assets, 'actual_hashes': actual_hashes,
                'facts': [r for r in self.rows('facts') if r['project_id'] == pid],
                'licenses': licenses, 'license_file_hashes': license_files,
                'project': next(r for r in self.rows('projects') if r['id'] == pid)}

    def publish_rights_status(self, project_id, platform):
        project = next(p for p in self.rows('projects') if p['id'] == project_id)
        assets = [a for a in self.rows('assets') if a['project_id'] == project_id]
        licenses = [l for l in self.rows('licenses') if l['project_id'] == project_id]
        approvals = [dict(r) for r in self.db.execute('SELECT * FROM publish_rights_approvals')]
        from rights_policy import clearance
        return clearance(project_id, platform, project['data'], assets, licenses, approvals)

    def review(self, cid, platform, persist=True, today=None, ignore_job=False):
        today = today or date.today()
        rev = self.latest(cid, platform)
        ev = self.evidence(cid, platform, rev)
        d, failures, warnings = rev['data'], [], []
        def block(code, detail):
            failures.append({'code': code, 'detail': detail})
        assets = {a['id']: a for a in ev['assets']}
        ids = d.get('asset_ids', [])
        if not ids or len(ids) != len(set(ids)) or set(ids) != set(assets):
            block('assets', '图片缺失或顺序表重复')
        for aid, a in assets.items():
            if ev['actual_hashes'][aid] != a['data']['sha256']:
                block('integrity', aid + ' 原文件已变更或缺失')
            if a['project_id'] != ev['content']['project_id']:
                block('facts', '混入其他项目图片')
            if a['data'].get('public_status') != 'public_source':
                block('privacy', aid + ' 公开状态待核验')
        from image_policy import assess
        image_check=assess(self,[assets[x] for x in ids if x in assets],ev['content']['project_id'])
        if image_check['effective_count']<9:
            block('image_count','至少9张有效且非近似重复图片；当前有效 '+str(image_check['effective_count']))
        if image_check['rejected']:
            block('image_quality','图片完整性/清晰度/项目相关性/近似重复检查未通过：'+dump(image_check['rejected']))
        if d.get('cover_asset') not in ids:
            block('assets', '封面不在本图组')
        # A single verified grant must cover every selected image, both usage and attribution.
        covered = False
        for lic in ev['licenses']:
            x = lic['data']
            evidence_path = self.root / (x.get('evidence_file') or '__missing__')
            covered = covered or (x.get('status') in ('authorized', 'owned') and bool(x.get('verified_by'))
                and bool(x.get('licensor')) and evidence_path.is_file()
                and platform in x.get('platforms', []) and x.get('commercial') is True
                and x.get('public_distribution') is True and set(ids).issubset(set(x.get('asset_ids', [])))
                and bool(ids) and (x.get('valid_from') or '9999-12-31') <= today.isoformat()
                and (x.get('expires_at') or '0000-01-01') >= today.isoformat()
                and x.get('attribution') == d.get('attribution')
                and x.get('terms_compatible') is True)
        license_evidence = covered
        if not ev['rule'] or d.get('rule_version') != self.setting('active_rule'):
            block('rules', '规则版本不匹配')
        rules = ev['rule']['data'] if ev['rule'] else {}
        if not re.fullmatch(r'.+ X .+', d.get('title', '')) or len(d.get('hashtags', [])) != rules.get('hashtag_count', 5):
            block('rules', '标题格式或话题数量不符合 Account Bible')
        if len(set(d.get('hashtags', []))) != len(d.get('hashtags', [])):
            block('rules', '话题重复')
        text = d.get('title', '') + d.get('body', '')
        if any(word in text for word in rules.get('banned_terms', [])):
            block('rules', '命中禁止的夸大或自有项目暗示')
        medium=ev['project']['data'].get('medium')
        medium_label='实景摄影' if medium=='photography' else '影像性质待人工核验' if medium=='unknown' else '效果图'
        if not d.get('source_url') or medium_label not in d.get('attribution', ''):
            block('facts', '缺少来源或效果图说明')
        facts = {r['id']: r['data'] for r in ev['facts']}
        participation=any(f.get('verified') is True and f.get('source') and f.get('kind')=='company_participation'
            and f.get('company')=='美华建设' and f.get('role') in ('design','construction','contractor') for f in facts.values())
        if not participation and re.search(r'(美华(?:建设)?|我司|本公司|我们|本团队).{0,18}(设计|承建|施工|打造|参与|作品|项目|案例)|由.{0,8}美华',text):
            block('facts','缺少 Fact Registry 公司参与依据，禁止把第三方项目描述成美华建设业绩')
        if not d.get('fact_ids') or any(fid not in facts or not facts[fid].get('verified') or not facts[fid].get('source') for fid in d.get('fact_ids', [])):
            block('facts', '事实白名单证据缺失')
        # Arbitrary prose is never green-lit by regex alone. Only reviewed, evidence-bound templates.
        template = ev['project']['data'].get('template', {}).get(platform)
        if template and 'image_order' not in template:
            template=template|{'image_order':template.get('asset_ids')}
        if d != template:
            block('semantic_review', '新文案或图片组合尚未通过逐句图文核验，须更新项目审核模板')
        if not ev['account'].get('history_verified'):
            block('history', '该平台历史内容尚未核验')
        if not ev['account'].get('platform_rules_verified'):
            block('platform', '账号适用的平台发布规则/图文规格尚未完成核验')
        selected_hashes = {a['data']['sha256'] for a in assets.values()}
        for h in self.rows('history'):
            if h['platform'] != platform:
                continue
            x = h['data']
            if (x.get('project_id') == ev['content']['project_id'] or
                x.get('title') == d.get('title') or selected_hashes.intersection(x.get('asset_hashes', []))):
                block('duplicate', '与已发布记录重复：' + h['id'])
        if any(not h['data'].get('asset_hashes') for h in self.rows('history') if h['platform'] == platform):
            warnings.append('部分历史图像指纹缺失，不能保证裁切或压缩变体去重；需人工视觉复核')
        binding = digest(ev)
        if not self.db.execute('SELECT 1 FROM approvals WHERE content_id=? AND platform=? AND version=? AND binding=?', (cid, platform, rev['version'], binding)).fetchone():
            block('approval', '该证据与稿件版本尚未人工批准')
        job = self.db.execute('SELECT state FROM jobs WHERE content_id=? AND platform=?', (cid, platform)).fetchone()
        if job and not ignore_job:
            block('job', '已有发布任务：' + job['state'])
        if self.setting('paused'):
            block('paused', '全局已暂停')
        rights = self.publish_rights_status(ev['content']['project_id'], platform)
        codes = {f['code'] for f in failures}
        other_blocks = codes - {'approval'}
        status = ('blocked' if other_blocks else 'rights_pending' if rights['status'] != 'publish_cleared'
                  else 'needs_approval' if codes else 'ready_to_publish')
        result = {'content_id': cid, 'platform': platform, 'version': rev['version'], 'binding': binding,
                  'image_check':image_check,'status': status, 'rights_status': rights['status'],
                  'rights_approval': {k: rights[k] for k in ('owner','evidence_ref','rationale','approved_at')},
                  'license_evidence_status': 'verified' if license_evidence else 'not_verified',
                  'hard_blocks': failures, 'warnings': warnings, 'reviewed_at': utcnow()}
        if persist:
            with self.db:
                self.db.execute('INSERT INTO reviews(content_id,platform,version,data,created_at) VALUES(?,?,?,?,?)', (cid, platform, rev['version'], dump(result), utcnow()))
                self.event('review', result)
        return result

    def approve(self, cid, platform, actor):
        if not actor.strip():
            raise ValueError('审批人不能为空')
        with self.db:
            r = self.review(cid, platform, persist=False)
            if any(x['code'] != 'approval' for x in r['hard_blocks']):
                raise ValueError('HARD BLOCK 未解除，禁止批准')
            self.db.execute('INSERT INTO approvals(content_id,platform,version,binding,actor,created_at) VALUES(?,?,?,?,?,?)', (cid, platform, r['version'], r['binding'], actor, utcnow()))
            self.event('approved', {'content_id': cid, 'platform': platform, 'version': r['version'], 'binding': r['binding'], 'actor': actor})
        return self.review(cid, platform)

    def approve_publish_rights(self, project_id, platform, owner, evidence_ref, rationale, confirmed_by_owner=False):
        if not confirmed_by_owner or not owner.strip() or not evidence_ref.strip() or not rationale.strip():
            raise ValueError('必须由人工 Owner 明确确认，并记录证据来源和批准理由')
        if platform not in PLATFORMS: raise ValueError('未知发布平台')
        project = next((p for p in self.rows('projects') if p['id'] == project_id), None)
        if not project: raise ValueError('项目不存在')
        from rights_policy import binding as rights_binding
        assets = [a for a in self.rows('assets') if a['project_id'] == project_id]
        licenses = [l for l in self.rows('licenses') if l['project_id'] == project_id]
        current = rights_binding(project['data'], assets, licenses)
        with self.db:
            self.db.execute('INSERT INTO publish_rights_approvals VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id,platform) DO UPDATE SET binding=excluded.binding,owner=excluded.owner,evidence_ref=excluded.evidence_ref,rationale=excluded.rationale,approved_at=excluded.approved_at',
                            (project_id, platform, current, owner.strip(), evidence_ref.strip(), rationale.strip(), utcnow()))
            self.event('publish_rights_owner_approved', {'project_id': project_id, 'binding': current,
                        'platform':platform,'owner': owner.strip(), 'evidence_ref': evidence_ref.strip(), 'rationale': rationale.strip()})
        return 'publish_cleared'

    def plan(self, start=None, horizon=7):
        start = start or date.today()
        booked = {r['content_id'] for r in self.db.execute('SELECT content_id FROM queue WHERE content_id IS NOT NULL')}
        candidates = []
        for p in self.rows('projects'):
            x = p['data']
            if not x.get('template') or any(h['data'].get('project_id') == p['id'] for h in self.rows('history')):
                continue
            cid = self.generate(p['id'])
            if cid in booked:
                continue
            reviews = [self.review(cid, pl, persist=False) for pl in PLATFORMS]
            rights_clear = all(not any(b['code'] == 'rights' for b in r['hard_blocks']) for r in reviews)
            owned = any(l['data'].get('status') == 'owned' and l['project_id'] == p['id'] for l in self.rows('licenses'))
            repetition = sum(h['data'].get('topic') == x['topic'] for h in self.rows('history'))
            score = (1000 if rights_clear else 0) + (100 if owned and rights_clear else 0) + x.get('editorial_score', 0) - 5 * repetition
            candidates.append((score, cid, x['topic'], rights_clear))
        candidates.sort(key=lambda x: (-x[0], x[1]))
        directions = self.setting('topic_directions')
        with self.db:
            for i in range(horizon):
                day = (start + timedelta(days=i)).isoformat()
                old = self.db.execute('SELECT * FROM queue WHERE day=?', (day,)).fetchone()
                if old and old['content_id']:
                    continue
                if candidates:
                    score, cid, topic, cleared = candidates.pop(0)
                    reason = f'规则排序分 {score}；' + ('权利范围通过，仍需其余审核' if cleared else '研究候选，版权未通过，不计入安全库存')
                else:
                    cid, topic, reason = None, directions[i % len(directions)], 'needs_assets：缺少可用项目；不编造素材，不自动拼凑内容'
                self.db.execute('INSERT INTO queue VALUES(?,?,?,?) ON CONFLICT(day) DO UPDATE SET content_id=excluded.content_id,topic=excluded.topic,reason=excluded.reason', (day, cid, topic, reason))
            self.event('queue_refreshed', {'from': start.isoformat(), 'days': horizon, 'mode': 'planning_only'})

    def package(self, cid, platform):
        r = self.review(cid, platform)
        d = self.latest(cid, platform)['data']
        folder = self.root / 'packages' / f'{cid}_{platform}_v{r["version"]}_{r["binding"][:10]}'
        folder.mkdir(parents=True, exist_ok=True)
        inventory = {a['id']: a['data'] for a in self.rows('assets')}
        files = []
        for i, aid in enumerate(d['asset_ids'], 1):
            a = inventory[aid]
            src = self.root / a['path']
            if not src.is_file() or hashlib.sha256(src.read_bytes()).hexdigest() != a['sha256']:
                raise ValueError('素材校验失败，不导出损坏文件')
            dst = folder / f'{i:02}{src.suffix}'
            shutil.copyfile(src, dst)
            assert hashlib.sha256(dst.read_bytes()).hexdigest() == a['sha256']
            files.append({'file': dst.name, 'asset_id': aid, 'sha256': a['sha256'], 'source_url': a['source_url']})
        text = d['title'] + '\n\n' + d['body'] + '\n\n' + d['attribution'] + '\n\n' + ' '.join('#'+x for x in d['hashtags'])
        (folder / '文案.txt').write_text(text, encoding='utf-8')
        (folder / 'manifest.json').write_text(json.dumps({'review': r, 'files': files, 'cover_asset': d['cover_asset'], 'scope': 'local_preview_only', 'live_review_required': True}, ensure_ascii=False, indent=2), encoding='utf-8')
        (folder / '先读我.txt').write_text(f'导出时状态：{r["status"]}\n此包只是本地快照，不是持久发布许可。每次发布前必须重新审核。\nrights_pending 内容不可发布；复制文件未重编码。\n', encoding='utf-8')
        with self.db:
            self.event('package_exported', {'content_id': cid, 'platform': platform, 'path': str(folder.relative_to(self.root)), 'status': r['status']})
        return folder

    def begin_manual(self, cid, platform):
        # Reserves one job before any operator submission. There is no network call.
        try:
            self.db.execute('BEGIN IMMEDIATE')
            r = self.review(cid, platform, persist=False)
            if r['status'] != 'ready_to_publish':
                raise ValueError('发布闸门未通过')
            cur = self.db.execute('INSERT INTO jobs(content_id,platform,version,binding,state) VALUES(?,?,?,?,?)', (cid, platform, r['version'], r['binding'], 'awaiting_manual'))
            self.event('manual_job_reserved', {'id': cur.lastrowid, 'content_id': cid, 'platform': platform})
            self.db.commit()
            return cur.lastrowid
        except Exception:
            self.db.rollback()
            raise

    def job_status(self, job_id, target, external_id=None, permalink=None, published_at=None):
        allowed = {'awaiting_manual': {'unknown', 'submitted', 'cancelled'}, 'submitted': {'unknown', 'platform_review', 'published', 'rejected'}, 'platform_review': {'unknown', 'published', 'rejected'}, 'unknown': set(), 'published': set(), 'rejected': set(), 'cancelled': set()}
        with self.db:
            job = self.db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not job or target not in allowed[job['state']]:
                raise ValueError('非法状态迁移；unknown 必须人工对账，不可自动重试')
            if target == 'published':
                self.validate_receipt(job['platform'], external_id, permalink, published_at)
            self.db.execute('UPDATE jobs SET state=?,external_id=?,permalink=?,published_at=? WHERE id=?', (target, external_id, permalink, published_at, job_id))
            self.event('job_status', {'job_id': job_id, 'from': job['state'], 'to': target, 'permalink': permalink})
            if target == 'published':
                self.record_history(job, external_id, permalink, published_at)

    @staticmethod
    def validate_receipt(platform, external_id, permalink, published_at):
        from urllib.parse import urlparse
        domains = {'douyin': ('douyin.com',), 'xiaohongshu': ('xiaohongshu.com', 'xhslink.com')}
        u = urlparse(permalink or '')
        if not external_id or u.scheme != 'https' or not any(u.hostname == d or (u.hostname or '').endswith('.'+d) for d in domains[platform]):
            raise ValueError('需要真实平台 ID 和官方域名链接')
        t = datetime.fromisoformat(published_at or '')
        if t.tzinfo is None or t > datetime.now(timezone.utc):
            raise ValueError('发布时间需含时区且不能在未来')

    def record_history(self, job, external_id, permalink, published_at):
        row = self.db.execute('SELECT data FROM revisions WHERE content_id=? AND platform=? AND version=?', (job['content_id'], job['platform'], job['version'])).fetchone()
        d = json.loads(row['data'])
        content = self.db.execute('SELECT * FROM contents WHERE id=?', (job['content_id'],)).fetchone()
        hashes = {r['id']: r['data']['sha256'] for r in self.rows('assets')}
        data = {'title': d['title'], 'project_id': content['project_id'], 'topic': content['topic'], 'asset_hashes': [hashes[x] for x in d['asset_ids']], 'external_id': external_id, 'permalink': permalink, 'published_at': published_at, 'cover_asset': d['cover_asset'], 'asset_type': 'render', 'source': 'operator_receipt'}
        self.db.execute('INSERT INTO history VALUES(?,?,?)', (f'job-{job["id"]}', job['platform'], dump(data)))
        for row in self.rows('assets'):
            if row['id'] in d['asset_ids']:
                row['data']['used'] = True
                self.db.execute('UPDATE assets SET data=? WHERE id=?', (dump(row['data']), row['id']))

    def pause(self, paused):
        with self.db:
            self.db.execute('UPDATE settings SET value=? WHERE key=?', (dump(paused), 'paused'))
            self.event('pause_changed', {'paused': paused})

    def import_registry(self, file, actor):
        """Explicit local administrator action; never infers or grants legal permission."""
        if not actor.strip():
            raise ValueError('需要录入责任人')
        payload = json.loads(Path(file).read_text(encoding='utf-8'))
        permitted = {'projects', 'assets', 'facts', 'licenses', 'accounts'}
        if not set(payload).issubset(permitted):
            raise ValueError('仅允许更新项目、素材、事实、许可和账号登记')
        with self.db:
            for table in ('accounts', 'projects', 'facts', 'assets', 'licenses'):
                for row in payload.get(table, []):
                    d = row['data']
                    if table == 'accounts':
                        if row['platform'] not in PLATFORMS:
                            raise ValueError('未知平台')
                        for flag in ('history_verified', 'platform_rules_verified'):
                            if d.get(flag) and not d.get(flag + '_evidence'):
                                raise ValueError('账号核验通过必须附证据记录')
                        self.db.execute('INSERT INTO accounts VALUES(?,?) ON CONFLICT(platform) DO UPDATE SET data=excluded.data', (row['platform'], dump(d)))
                    elif table == 'projects':
                        self.db.execute('INSERT INTO projects VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data', (row['id'], dump(d)))
                    else:
                        if table == 'assets':
                            path = (self.root / d['path']).resolve()
                            if not path.is_relative_to(self.root.resolve()) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != d['sha256']:
                                raise ValueError('素材必须在素材库内且哈希一致')
                        if table == 'licenses' and d.get('status') in ('authorized', 'owned'):
                            proof = (self.root / (d.get('evidence_file') or '__missing__')).resolve()
                            if not proof.is_relative_to(self.root.resolve()) or not proof.is_file() or not d.get('verified_by') or not d.get('licensor'):
                                raise ValueError('许可录入需证据文件、许可方及人工核验人')
                        self.db.execute(f'INSERT INTO {table} VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET project_id=excluded.project_id,data=excluded.data', (row['id'], row['project_id'], dump(d)))
            self.event('registry_import', {'actor': actor, 'file_sha256': hashlib.sha256(Path(file).read_bytes()).hexdigest(), 'counts': {k: len(v) for k, v in payload.items()}})
        return '登记完成；旧审批将随证据变化失效；许可真实性仍由责任人确认'

    def today(self, start=None):
        start = start or date.today()
        rows, ready = [], 0
        for q in self.db.execute('SELECT * FROM queue WHERE day>=? AND day<? ORDER BY day', (start.isoformat(), (start + timedelta(days=7)).isoformat())):
            if q['content_id']:
                results = [self.review(q['content_id'], p, persist=False) for p in PLATFORMS]
                ready += int(all(r['status'] == 'ready_to_publish' for r in results))
                status = ' / '.join(p + ': ' + r['status'] for p, r in zip(PLATFORMS, results))
                reasons = '；'.join(sorted({b['detail'] for r in results for b in r['hard_blocks']}))
            else:
                status, reasons = 'needs_assets', q['reason']
            rows.append('<tr>' + ''.join('<td>' + html.escape(str(x or '')) + '</td>' for x in [q['day'], q['topic'], status, reasons]) + '</tr>')
        page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>美华建设 · 今日待处理</title><style>body{font:16px/1.7 system-ui;max-width:1150px;margin:45px auto;padding:0 24px;background:#f6f4ef;color:#272b29}h1{font-size:28px}table{border-collapse:collapse;width:100%;background:white}td,th{padding:14px;text-align:left;border-bottom:1px solid #ddd;vertical-align:top}a{color:#315746}.note{padding:20px;background:#e7ece5}small{color:#555}</style>'''
        page += f'<h1>美华建设 · 今日待处理</h1><p>生成于 {html.escape(utcnow())} · 本地手动触发 · 当前暂停：{self.setting("paused")}</p><div class="note"><b>先处理素材授权与账号资料。</b><br>七天计划槽位 {len(rows)}；双平台审核可发布 {ready} 篇。未授权素材不会被排入真实发布。<br>本页为只读快照；刷新内容请运行“更新今日.cmd”，暂停请运行“暂停.cmd”。没有后台自动发布进程。</div>'
        page += '<p><a href="README.md">使用说明</a> · <a href="阶段状态.md">阶段状态</a> · <a href="packages/">本地预览包</a></p><table><tr><th>计划日</th><th>母题</th><th>状态</th><th>待处理</th></tr>' + ''.join(rows) + '</table><p>计划日期不是已批准排期；平台与受众时区待确认。页面不提供绕过审核的发布按钮。</p></html>'
        pending = []
        for content in self.db.execute('SELECT id FROM contents').fetchall():
            for platform in PLATFORMS:
                r = self.review(content['id'], platform, persist=False)
                pending.append(f'<li>{html.escape(content["id"])} / {platform}：{r["status"]}（版本 {r["version"]}）</li>')
        page = page.replace('</html>', '<h2>所有待处理稿件（含过期计划）</h2><ul>' + ''.join(pending) + '</ul></html>')
        (self.root / '今日待处理.html').write_text(page, encoding='utf-8')
        return {'queue_slots': len(rows), 'ready_contents': ready}

    def run(self, start=None):
        if self.setting('paused'):
            return self.today(start)
        self.plan(start)
        for row in self.db.execute('SELECT id FROM contents').fetchall():
            for platform in PLATFORMS:
                self.package(row['id'], platform)
        return self.today(start)


def main():
    parser = argparse.ArgumentParser(description='美华建设本地内容工作流；无网络发布功能')
    parser.add_argument('--root', type=Path, default=ROOT)
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('init')
    sub.add_parser('run')
    sub.add_parser('pause')
    sub.add_parser('resume')
    sub.add_parser('today')
    registry = sub.add_parser('import-registry')
    registry.add_argument('file', type=Path)
    registry.add_argument('--actor', required=True)
    status_parser = sub.add_parser('job-status')
    status_parser.add_argument('job_id', type=int)
    status_parser.add_argument('state', choices=['unknown', 'submitted', 'platform_review', 'published', 'rejected', 'cancelled'])
    status_parser.add_argument('--external-id')
    status_parser.add_argument('--permalink')
    status_parser.add_argument('--published-at')
    for name in ('review', 'package', 'approve', 'begin-manual'):
        p = sub.add_parser(name)
        p.add_argument('content_id')
        p.add_argument('platform', choices=PLATFORMS)
        if name == 'approve':
            p.add_argument('--actor', required=True)
    owner = sub.add_parser('approve-publish-rights')
    owner.add_argument('project_id')
    owner.add_argument('platform', choices=PLATFORMS)
    owner.add_argument('--owner', required=True)
    owner.add_argument('--evidence', required=True)
    owner.add_argument('--rationale', required=True)
    owner.add_argument('--confirm-owner', action='store_true')
    args = parser.parse_args()
    app = OS(args.root)
    try:
        if args.cmd == 'init':
            app.seed(args.root / 'seed.json')
            result = 'initialized'
        elif args.cmd == 'run':
            result = app.run()
        elif args.cmd == 'today':
            result = app.today()
        elif args.cmd in ('pause', 'resume'):
            app.pause(args.cmd == 'pause')
            result = app.today()
        elif args.cmd == 'import-registry':
            result = app.import_registry(args.file, args.actor)
        elif args.cmd == 'job-status':
            app.job_status(args.job_id, args.state, args.external_id, args.permalink, args.published_at)
            result = '状态已记录；本程序未执行任何平台上传或发布'
        elif args.cmd == 'approve':
            result = app.approve(args.content_id, args.platform, args.actor)
        elif args.cmd == 'begin-manual':
            result = app.begin_manual(args.content_id, args.platform)
        elif args.cmd == 'approve-publish-rights':
            result = app.approve_publish_rights(args.project_id, args.platform, args.owner, args.evidence, args.rationale, args.confirm_owner)
        else:
            result = getattr(app, args.cmd)(args.content_id, args.platform)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    except Exception as exc:
        with app.db:
            app.event('error', {'command': args.cmd, 'type': type(exc).__name__, 'message': str(exc)})
        raise
    finally:
        app.close()


if __name__ == '__main__':
    main()
