"""Fail-closed preparation-only production worker; no API activation."""
import argparse
import json
from pathlib import Path
import os
import sqlite3
import sys


def preflight(root):
    root = Path(root).resolve()
    required = ('content.sqlite', 'config.json', 'seed.json', 'media', 'rules')
    if any(not (root / name).exists() for name in required):
        raise ValueError('生产资料目录不完整；必须使用经过验证的生产备份恢复目录')
    config = json.loads((root / 'config.json').read_text(encoding='utf-8'))
    if config.get('autonomy') != 'human_approval':
        raise ValueError('当前生产准备阶段必须保持 human_approval')
    from pipeline import Runtime
    app = Runtime(root)
    try:
        if app.environment != 'production':
            raise ValueError('禁止将 Mock 数据目录用于生产部署')
        if app.db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('生产数据库完整性检查失败')
        if any(app.adapter(p).capabilities().get('publish') for p in ('douyin', 'xiaohongshu')):
            raise ValueError('此入口仅允许内容准备；正式发布须通过独立首发验收')
        return {'environment': 'production', 'mode': 'preparation_only',
                'ai_mode': 'live_configuration' if any(os.environ.get(k) for k in ('AI_PROVIDER','AI_BASE_URL','AI_API_KEY','MODEL_FAST','MODEL_MAIN','MODEL_REASONING')) else 'isolated_mock_test',
                'autonomous_publish': False, 'cloud_deployed': False,
                'platforms': {p: app.adapter(p).capabilities()['status']
                              for p in ('douyin', 'xiaohongshu')}}
    finally:
        app.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--run', action='store_true')
    args = parser.parse_args()
    try:
        secret_file=os.environ.get('AI_API_KEY_FILE')
        if secret_file and not os.environ.get('AI_API_KEY'):
            path=Path(secret_file).resolve()
            if path.is_relative_to(args.root.resolve()):raise ValueError('Secret must be outside data and backup root')
            os.environ['AI_API_KEY']=path.read_text(encoding='utf-8').strip()
        result = preflight(args.root)
    except Exception:
        # No raw exception/config/credentials in cloud process logs.
        print('Production preflight failed; check data directory and preparation-only policy.', file=sys.stderr)
        sys.exit(1)
    print(json.dumps(result), flush=True)
    if args.run:
        os.execv(sys.executable, [sys.executable, str(Path(__file__).with_name('runner.py')),
                                '--root', str(args.root.resolve()), 'worker'])
