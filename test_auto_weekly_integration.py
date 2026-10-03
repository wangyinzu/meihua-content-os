"""Automatic Weekly integration with real guards/SQLite and isolated connectors."""
import base64
import copy
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cloud_control_gate import read_control
from content_os import dump
from fixtures import init_mock
from live_ai_dry_run import PreparationRuntime
from model_adapter import ResponsesAdapter
from persistence import export_state, restore_state, validate
from six_project_production import durable_candidates
from weekly_automation import authorize_budget, create_plan, execute, schema


NOW = datetime(2026, 10, 2, 1, 0, tzinfo=timezone.utc)
WINDOWS = {'timezone': 'Asia/Shanghai', 'daily': [
    {'weekdays': list(range(1, 8)), 'start': '08:45', 'end': '12:15'}]}
ENV = {'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': 'schedule',
       'GITHUB_RUN_ID': 'isolated-auto-run', 'AI_PROVIDER': 'openai_compatible',
       'AI_BASE_URL': 'https://example.invalid/v1', 'AI_API_KEY': 'ISOLATED_TEST_KEY',
       'MODEL_FAST': 'gpt-6-luna', 'MODEL_MAIN': 'gpt-6-luna',
       'MODEL_REASONING': 'gpt-6-luna', 'AI_RUN_WINDOWS': json.dumps(WINDOWS),
       'MAX_AI_CALLS_PER_HOUR': '84', 'MAX_AI_CALLS_PER_DAY': '84'}
if os.environ.get('SYSTEMROOT'):
    ENV['SYSTEMROOT'] = os.environ['SYSTEMROOT']


class FrozenDateTime(datetime):
    value = NOW

    @classmethod
    def now(cls, tz=None):
        return cls.value.astimezone(tz) if tz else cls.value.replace(tzinfo=None)


class AutoWeeklyIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.fixture.cleanup)
        cls.base = Path(cls.fixture.name)
        app = init_mock(cls.base / 'live_ai', base=Path(__file__).parent, count=14)
        cls.addClassCleanup(app.close)
        with app.db:
            for table in ('assets', 'facts', 'licenses', 'projects'):
                key = 'id' if table == 'projects' else 'project_id'
                app.db.execute(f"DELETE FROM {table} WHERE {key} NOT LIKE 'mock-%'")
            app.db.execute('UPDATE settings SET value=? WHERE key="environment"', (dump('production'),))
            for project in app.rows('projects'):
                project['data'].update(ai_processing_allowed=True, test_only=False, medium='rendering')
                app.db.execute('UPDATE projects SET data=? WHERE id=?', (dump(project['data']), project['id']))
            for asset in app.rows('assets'):
                asset['data'].update(ai_processing_allowed=True, durable_store='isolated_test_fixture')
                app.db.execute('UPDATE assets SET data=? WHERE id=?', (dump(asset['data']), asset['id']))
        app.config.update(ai_enabled=True, publishing_disabled=True, autonomy='human_approval')
        app.config_path.write_text(dump(app.config), encoding='utf-8')
        schema(app)
        cls.ids = [f'mock-{i:02}' for i in range(1, 15)]
        cls.plan = create_plan(app, cls.ids, NOW)
        app.close()
        public = init_mock(cls.base / 'public_test', base=Path(__file__).parent, count=0)
        public.close()
        (cls.base / 'live_ai' / 'ai_config.json').write_text(dump({
            'verified_image_token_upper_bound': 12000, 'maximum_attempts': 1,
            'primary_only': True}), encoding='utf-8')
        authorize_budget(cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.fixture.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'runtime'
        shutil.copytree(self.base, self.root)
        self.env = patch.dict(os.environ, ENV, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)
        FrozenDateTime.value = NOW
        self.control = {'version': 1, 'paused': False, 'ai_enabled': True,
                        'publishing_disabled': True, 'autonomous_operation': True}
        self.requests = []; self.delays = []; self.snapshots = []; self.repair_inputs = []
        self.rate_failures = 0; self.inject_quality_issue = False
        self.inject_invalid_review = False

    def save(self, payload):
        validate(payload)
        self.snapshots.append(copy.deepcopy(payload))

    def transport(self, app, model, instruction, data, images):
        self.requests.append((model, copy.deepcopy(app.ai_call_options)))
        if self.rate_failures:
            self.rate_failures -= 1
            body = {'error': {'code': 'rate_limit_exceeded', 'type': 'rate_limit_error',
                              'message': 'Requests per minute reached'}}
            raise urllib.error.HTTPError('https://example.invalid/v1/responses', 429, 'limited',
                                         {'X-RateLimit-Remaining-Requests': '0'},
                                         io.BytesIO(json.dumps(body).encode()))
        if 'copies' in data:
            if self.inject_invalid_review:
                self.inject_invalid_review = False
                value = {'approved': 'invalid'}
            else:
                bad = any('red carpet' in d['body'] for d in data['copies'])
                value = {'approved': not bad, 'confidence': 0.9,
                         'issues': [{'category': 'image_text_mismatch',
                                     'message': 'No red carpet appears in the supplied test images.'}]
                         if bad else [], 'reviewed_asset_ids': data['visible_asset_ids']}
        elif 'assets' in data:
            value = {'assets': [{'asset_id': a['id'], 'quality_ok': True,
                                'project_relevant': True, 'description': 'Rectangular colored forms.'}
                               for a in data['assets']]}
        elif 'current_decision' in data:
            self.repair_inputs.append(copy.deepcopy(data))
            value = copy.deepcopy(data['current_decision'])
            for d in value['platforms'].values():
                d['body'] = d['body'].replace('A red carpet appears.', 'Rectangular forms overlap.')
        else:
            candidate = data['eligible_projects'][0]
            value = {'selected_project': candidate['id'], 'candidates': [], 'rejected': [],
                     'reason': 'Visible test geometry', 'risks': [], 'confidence': 0.9,
                     'visual_analysis': [], 'platforms': copy.deepcopy(candidate['templates'])}
            for platform, d in value['platforms'].items():
                d['title'] = candidate['id'] + ' X Color'
                d['body'] = candidate['id'] + ' ' + platform + ' colored rectangles define distinct edges.'
                if self.inject_quality_issue and candidate['id'] == self.ids[0]:
                    d['body'] += ' A red carpet appears.'
        return {'status': 'completed', 'usage': {'input_tokens': 20, 'output_tokens': 30,
                                                'total_tokens': 50},
                'output': [{'type': 'message', 'content': [{'type': 'output_text',
                                                          'text': json.dumps(value)}]}]}

    def automatic_execute(self):
        def adapter(app):
            return ResponsesAdapter(app, transport=lambda *args: self.transport(app, *args),
                                    sleeper=self.delays.append)
        def control_fetch(_=None):
            return read_control(fetch=lambda req: {
                'content': base64.b64encode(json.dumps(self.control).encode()).decode()})
        with patch('ai_guardrails.datetime', FrozenDateTime), \
             patch('weekly_automation.datetime', FrozenDateTime), \
             patch('cloud_control_gate.read_control', side_effect=control_fetch), \
             patch('six_project_production.ResponsesAdapter', side_effect=adapter), \
             patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('real network forbidden in fixture')), \
             patch('weekly_automation.GitHubBranchStore') as store, \
             patch('weekly_automation.notify_projection'):
            store.return_value.save.side_effect = self.save
            return execute(self.root)

    def test_auto_execute_full_production_retries_review_and_preserves_shared_visuals(self):
        self.rate_failures = 2; self.inject_quality_issue = True; self.inject_invalid_review = True
        result = self.automatic_execute()
        self.assertEqual((result['state'], result['completed'], result['failed']),
                         ('production_complete', 14, 0))
        self.assertEqual(self.delays[:2], [10, 20])
        self.assertEqual(len(self.requests), 76)
        self.assertEqual(len(self.repair_inputs), 1)
        repair = self.repair_inputs[0]
        self.assertEqual(len(repair['locked_visual_package']['asset_ids']), 9)
        for draft in repair['current_decision']['platforms'].values():
            self.assertEqual(draft['asset_ids'], repair['locked_visual_package']['asset_ids'])
            self.assertEqual(draft['image_order'], repair['locked_visual_package']['image_order'])
        self.assertTrue(all(options['manual_override'] is False and
                            options['trigger_source'] == 'weekly_scheduler'
                            for _, options in self.requests))
        app = PreparationRuntime(self.root / 'live_ai')
        try:
            slots = app.db.execute('SELECT * FROM weekly_slots ORDER BY ordinal').fetchall()
            self.assertEqual(len(slots), 14)
            self.assertTrue(all(s['status'] == 'production_complete' for s in slots))
            self.assertEqual(app.db.execute('SELECT COUNT(*) FROM weekly_slot_failures').fetchone()[0], 0)
            self.assertEqual(app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0], 0)
            self.assertEqual(app.db.execute('SELECT COUNT(*) FROM ai_calls WHERE error_code="http_429"').fetchone()[0], 2)
            self.assertEqual(app.db.execute('SELECT COUNT(*) FROM ai_calls WHERE state="failed" AND reserved_cost IS NOT NULL').fetchone()[0], 0)
            call_states = {row['id']: row['state'] for row in app.db.execute('SELECT id,state FROM ai_calls')}
            attempts = []
            for decision in app.db.execute('SELECT input_refs,call_ids FROM ai_decisions'):
                evidence = json.loads(decision['call_ids'])
                self.assertTrue(evidence)
                self.assertTrue(all(call_states[cid] == 'completed' for cid in evidence))
                attempts.extend(json.loads(decision['input_refs'])['attempt_call_ids'])
            self.assertEqual(sum(call_states[cid] == 'failed' for cid in attempts), 2)
            for slot in slots:
                package = app.visual_package(slot['content_id'])
                self.assertEqual(len(package['asset_ids']), 9)
                for platform in ('douyin', 'xiaohongshu'):
                    draft = app.latest(slot['content_id'], platform)['data']
                    self.assertEqual(draft['asset_ids'], package['asset_ids'])
                    self.assertEqual(draft['image_order'], package['image_order'])
                    self.assertEqual(draft['cover_asset'], package['cover_asset'])
                    review = app.review(slot['content_id'], platform, persist=False)
                    self.assertNotIn('ai_review', [block['code'] for block in review['hard_blocks']])
            self.assertTrue(app.config['publishing_disabled'])
            self.assertEqual(durable_candidates(app, history_app=app), [])
            with self.assertRaisesRegex(ValueError, 'insufficient_unique_inventory:0/14'):
                create_plan(app, self.ids, NOW + timedelta(weeks=52))
        finally:
            app.close()
        restored = Path(self.tmp.name) / 'restored'
        restore_state(self.snapshots[-1], restored)
        self.assertEqual(validate(export_state(restored))['sha256'], self.snapshots[-1]['sha256'])

    def test_auto_time_window_and_closed_gate_still_block_provider(self):
        FrozenDateTime.value = NOW.replace(hour=6)
        with self.assertRaisesRegex(RuntimeError, 'outside_run_window'):
            self.automatic_execute()
        self.assertEqual(self.requests, [])
        FrozenDateTime.value = NOW; self.control['ai_enabled'] = False
        result = self.automatic_execute()
        self.assertEqual(result['state'], 'paused')
        self.assertEqual(result['reason'], 'cloud_ai_disabled')
        self.assertEqual(self.requests, [])


if __name__ == '__main__':
    unittest.main()
