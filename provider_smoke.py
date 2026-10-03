"""One-request, isolated provider smoke test; never loads durable business state."""
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from content_os import dump
from model_adapter import AIUnavailable, ResponsesAdapter


MODEL = 'gpt-6-luna'


def validate_bypass(environ):
    if environ.get('MEIHUA_TEST_SMOKE_BYPASS') != 'true':
        raise SystemExit('test_smoke_bypass_not_enabled')
    if environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch':
        raise SystemExit('test_smoke_requires_manual_dispatch')
    if environ.get('MEIHUA_TEST_SMOKE_MAX_CALLS') != '1':
        raise SystemExit('test_smoke_call_limit_must_be_one')
    if any(environ.get(key) != MODEL for key in ('MODEL_FAST', 'MODEL_MAIN', 'MODEL_REASONING')):
        raise SystemExit('test_smoke_model_mismatch')
    if not environ.get('AI_API_KEY'):
        raise SystemExit('pending_ai_credentials')


class SmokeRuntime:
    environment = 'test_smoke'

    def __init__(self, root):
        self.root = Path(root)
        self.db = sqlite3.connect(self.root / 'smoke.sqlite')
        self.db.row_factory = sqlite3.Row
        self.ai_run_id = 'provider-smoke'

    def notify(self, *_args):
        pass

    def close(self):
        self.db.close()


def main():
    validate_bypass(os.environ)
    try:
        with tempfile.TemporaryDirectory(prefix='meihua-provider-smoke-') as temp:
            app = SmokeRuntime(temp)
            config = {
                'daily_tokens': 4096, 'weekly_tokens': 4096, 'emergency_usd_cap': 0.25,
                'max_output_tokens': 64, 'max_input_bytes': 4096, 'image_token_reserve': 1,
                'max_images': 1, 'timeout_seconds': 30, 'maximum_attempts': 1,
                'primary_only': True, 'prices_per_million': {},
                'reasoning_effort': {'fast': 'medium', 'main': 'medium', 'reasoning': 'medium'},
            }
            (app.root / 'ai_config.json').write_text(dump(config), encoding='utf-8')
            adapter = ResponsesAdapter(app)
            adapter.upstream_attempt_limit = 1
            try:
                result, call_ids = adapter.call(
                    'daily', 'fast', {'purpose': 'provider_access_smoke'},
                    datetime.now(timezone.utc),
                    'Return exactly this JSON object: {"ok":true}.',
                )
                if len(call_ids) != 1 or result.get('ok') is not True:
                    raise AIUnavailable('provider_smoke_invalid_response')
                call = app.db.execute('SELECT model,state,input_tokens,output_tokens,total_tokens,cached_tokens FROM ai_calls WHERE id=?', (call_ids[0],)).fetchone()
                detail = app.db.execute('SELECT reasoning_effort,reasoning_tokens FROM ai_call_details WHERE call_id=?', (call_ids[0],)).fetchone()
                if call['model'] != MODEL or call['state'] != 'completed' or detail['reasoning_effort'] != 'medium':
                    raise AIUnavailable('provider_smoke_model_or_effort_mismatch')
                print('provider_smoke=passed calls=1 model='+call['model']+' reasoning_effort='+detail['reasoning_effort']+
                      ' input_tokens='+str(call['input_tokens'])+' output_tokens='+str(call['output_tokens'])+
                      ' total_tokens='+str(call['total_tokens'])+' cached_tokens='+str(call['cached_tokens'])+
                      ' reasoning_tokens='+str(detail['reasoning_tokens']))
                return 0
            except AIUnavailable as exc:
                print('provider_smoke=failed error='+str(exc))
                detail=app.db.execute('SELECT error_detail FROM ai_call_details WHERE error_detail IS NOT NULL ORDER BY rowid DESC LIMIT 1').fetchone()
                if detail:print('provider_error_detail='+detail['error_detail'])
                return 1
            finally:
                app.close()
    finally:
        os.environ['MEIHUA_TEST_SMOKE_BYPASS'] = 'false'


if __name__ == '__main__':
    raise SystemExit(main())
