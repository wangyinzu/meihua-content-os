"""Provider contract and durable, network-free mock. No undocumented platform APIs."""
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Protocol
import hashlib
import json
import sqlite3


class PendingIntegration(RuntimeError): pass
class SafeRetry(RuntimeError):
    """Provider positively confirms no request was accepted."""
class OutcomeUnknown(RuntimeError): pass


@dataclass(frozen=True)
class Receipt:
    external_id: str
    state: str
    url: str
    published_at: str | None


class PublishingAdapter(Protocol):
    supports_idempotency: bool
    def capabilities(self) -> dict: ...
    def submit(self, key: str, payload: dict, now: str) -> Receipt: ...
    def lookup(self, key: str, now: str) -> Receipt | None: ...
    def metrics(self, external_id: str, window: str, now: str) -> dict: ...


class OfficialAdapter:
    supports_idempotency = False
    def __init__(self, platform): self.platform = platform
    def capabilities(self):
        return {'platform': self.platform, 'status': 'pending_integration', 'publish': False, 'query': False, 'analytics': False, 'scopes': []}
    def submit(self, *args, **kwargs): raise PendingIntegration('尚无已验证的官方发布连接；没有执行网络请求')
    def lookup(self, *args, **kwargs): raise PendingIntegration('官方状态查询待接入')
    def metrics(self, *args, **kwargs): raise PendingIntegration('官方数据读取待接入')


class MockAdapter:
    supports_idempotency = True
    def __init__(self, root, platform, scenario='success'):
        self.root, self.platform, self.scenario = Path(root), platform, scenario
        if platform not in ('douyin', 'xiaohongshu'):
            raise ValueError('未知平台')
        self.db = sqlite3.connect(self.root / 'mock_remote.sqlite', timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS remote_posts(key TEXT PRIMARY KEY,platform TEXT NOT NULL,payload_hash TEXT NOT NULL,external_id TEXT UNIQUE NOT NULL,state TEXT NOT NULL,published_at TEXT,polls INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS calls(key TEXT PRIMARY KEY,attempts INTEGER NOT NULL);
        ''')
    def close(self): self.db.close()
    def capabilities(self):
        return {'platform': self.platform, 'status': 'mock_only', 'publish': True, 'query': True, 'analytics': True, 'scopes': ['SIMULATION_ONLY'], 'idempotency': True}
    def receipt(self, r):
        return Receipt(r['external_id'], r['state'], f'mock://{self.platform}/{r["external_id"]}', r['published_at'])
    def submit(self, key, payload, now):
        if payload.get('environment') != 'mock' or payload.get('asset_origin') != 'generated_test_fixture':
            raise ValueError('Mock 只接收明确标记的测试素材；不能接收第三方项目')
        hashed = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.db:
            existing = self.db.execute('SELECT * FROM remote_posts WHERE key=?', (key,)).fetchone()
            if existing:
                if existing['payload_hash'] != hashed:
                    raise ValueError('相同幂等键不能改变稿件')
                return self.receipt(existing)
            self.db.execute('INSERT INTO calls VALUES(?,1) ON CONFLICT(key) DO UPDATE SET attempts=attempts+1', (key,))
            attempts = self.db.execute('SELECT attempts FROM calls WHERE key=?', (key,)).fetchone()[0]
        if self.scenario == 'fail_before_once' and attempts == 1:
            raise SafeRetry('MOCK：确认未接收，允许原任务重试')
        if self.scenario == 'fail_always':
            raise SafeRetry('MOCK：持续拒绝，未接收')
        if self.scenario == 'timeout_before_once' and attempts == 1:
            raise OutcomeUnknown('MOCK：发送前断线，结果待核对')
        state = 'platform_review' if self.scenario == 'review_then_publish' else ('rejected' if self.scenario == 'reject' else 'published')
        external_id = 'MOCK-' + hashlib.sha256(key.encode()).hexdigest()[:20]
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO remote_posts VALUES(?,?,?,?,?,?,0)', (key, self.platform, hashed, external_id, state, now if state == 'published' else None))
        if self.scenario == 'timeout_after_once' and attempts == 1:
            raise OutcomeUnknown('MOCK：服务端已接收，客户端未收到回执')
        return self.receipt(self.db.execute('SELECT * FROM remote_posts WHERE key=?', (key,)).fetchone())
    def lookup(self, key, now):
        if self.scenario == 'query_unavailable':
            raise OutcomeUnknown('MOCK：查询不可用；不得重发')
        r = self.db.execute('SELECT * FROM remote_posts WHERE key=?', (key,)).fetchone()
        if r is None: return None  # Authoritative in this local mock only.
        if r['platform'] != self.platform: raise ValueError('平台不匹配')
        if r['state'] == 'platform_review':
            with self.db:
                self.db.execute('UPDATE remote_posts SET state=?,published_at=?,polls=polls+1 WHERE key=?', ('published', now, key))
            r = self.db.execute('SELECT * FROM remote_posts WHERE key=?', (key,)).fetchone()
        return self.receipt(r)
    def metrics(self, external_id, window, now):
        r = self.db.execute('SELECT * FROM remote_posts WHERE external_id=? AND platform=?', (external_id, self.platform)).fetchone()
        if not r or r['state'] != 'published': raise ValueError('模拟作品不存在或未发布')
        seed = int(hashlib.sha256(external_id.encode()).hexdigest()[:6], 16)
        factor = {'24h': 1, '72h': 2, '7d': 4}[window]
        views = (300 + seed % 1200) * factor
        return {'source': 'mock', 'observed_at': now, 'exposure': views * 2, 'views': views,
                'likes': (10 + seed % 30) * factor, 'saves': (4 + seed % 21) * factor,
                'comments': (seed % 7) * factor, 'shares': (seed % 5) * factor,
                'follows': None, 'traffic_type': 'synthetic', 'denominator': 'views',
                'definition': 'MOCK 累计指标；仅用于流程验证，不代表真实账号表现'}
