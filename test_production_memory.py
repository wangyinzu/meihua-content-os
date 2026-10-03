"""Internal production learning stays separate from published market evidence."""
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from content_os import dump, digest
from fixtures import init_mock
from learning import context, production_context, sync_production, SQLiteMetadataIndex
from persistence import export_state, restore_state
from pipeline import Runtime
from weekly_automation import schema as weekly_schema


class ProductionMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_tmp = tempfile.TemporaryDirectory()
        cls.fixture_root = Path(cls.fixture_tmp.name) / 'fixture'
        app = init_mock(cls.fixture_root, count=14)
        app.close()

    @classmethod
    def tearDownClass(cls):
        cls.fixture_tmp.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        shutil.copytree(self.fixture_root, self.root / 'public_test')
        self.app = Runtime(self.root / 'public_test')
        self.app.config['publishing_disabled'] = True
        self.app.config['ai_enabled'] = False
        self.app.config_path.write_text(dump(self.app.config), encoding='utf-8')

    def tearDown(self):
        self.app.close()
        self.tmp.cleanup()

    def completed(self, count=1, status='production_complete'):
        weekly_schema(self.app)
        from model_adapter import schema as ai_schema
        ai_schema(self.app)
        now = '2026-10-03T04:00:00+00:00'
        with self.app.db:
            self.app.db.execute('''INSERT OR IGNORE INTO weekly_plans
                (id,week_start,timezone,state,expected,started_at,updated_at)
                VALUES('week-test','2026-10-05','Asia/Shanghai','production_complete',14,?,?)''', (now, now))
        contents = []
        for i in range(count):
            pid = f'mock-{i+1:02}'
            project = next(p['data'] for p in self.app.rows('projects') if p['id'] == pid)
            project.update(source='https://studio.example/projects/' + pid,
                           architecture_type='house', materials=['wood'])
            with self.app.db:
                self.app.db.execute('UPDATE projects SET data=? WHERE id=?', (dump(project), pid))
            cid = self.app.generate(pid)
            for platform in ('douyin', 'xiaohongshu'):
                draft = self.app.latest(cid, platform)['data']
                draft.update(title=f'模拟作品 {i+1}',
                             body=f'矩形色块围合出第{i+1}组空间的明暗节奏。画面中的留白串联各段视线。',
                             hashtags=['空间', '设计'])
                version = self.app.add_revision(cid, platform, draft)
                review = {'internal_production_status': 'complete',
                          'hard_blocks': [{'code': 'approval'}, {'code': 'rights'}, {'code': 'publishing_disabled'}]}
                with self.app.db:
                    self.app.db.execute('''INSERT INTO reviews(content_id,platform,version,data,created_at)
                        VALUES(?,?,?,?,?)''', (cid, platform, version, dump(review), now))
            decision = {'selected_project': pid, 'platforms': {
                p: self.app.latest(cid, p)['data'] for p in ('douyin', 'xiaohongshu')},
                'independent_review': {'approved': True, 'issues': []}}
            with self.app.db:
                self.app.db.execute('INSERT INTO ai_decisions VALUES(?,?,?,?,?,?,?,?)',
                    ('fixture:' + cid, now, self.app.environment, 'editor', 'fixture', '{}', dump(decision), '[]'))
            day = (date(2026, 10, 5) + timedelta(days=i % 7)).isoformat()
            role = 'primary' if i < 7 else 'backup'
            with self.app.db:
                self.app.db.execute('''INSERT INTO weekly_slots
                    (plan_id,day,role,content_id,project_id,status,ordinal)
                    VALUES('week-test',?,?,?,?,?,?)''', (day, role, cid, pid, status, i))
            contents.append(cid)
        return contents

    def memory_rows(self):
        return [dict(r) for r in self.app.db.execute('SELECT * FROM content_memory ORDER BY id')]

    def test_fourteen_unpublished_completed_backfill_is_idempotent_and_portable(self):
        contents = self.completed(14)
        self.assertEqual(self.memory_rows(), [])
        memory = context(self.app)
        self.assertTrue(memory['production_quality']['history'])
        self.assertLessEqual(len(memory['production_quality']['history']), 14)
        self.assertEqual(memory['production_quality']['source_preferences'], {'studio.example': 14})
        before = self.memory_rows()
        self.assertEqual(len(before), 14)
        context(self.app)
        self.assertEqual(self.memory_rows(), before)
        self.assertEqual({r['id'] for r in before}, {'production:' + cid for cid in contents})
        for row in before:
            record = json.loads(row['data'])
            self.assertEqual(record['kind'], 'production_quality')
            self.assertFalse(record['market_feedback'])
            self.assertEqual(set(record['copies']), {'douyin', 'xiaohongshu'})
            self.assertEqual(len(record['visual_package']['asset_ids']), 9)
            self.assertEqual(record['visual_package']['image_order'], record['visual_package']['asset_ids'])
            self.assertEqual(record['visual_package']['cover_asset'], record['visual_package']['asset_ids'][0])
            self.assertTrue(all(copy['opening'] for copy in record['copies'].values()))
            self.assertTrue(record['independent_review']['approved'])
            self.assertTrue(all(review['internal_production_status'] == 'complete' for review in record['review'].values()))
            self.assertTrue(all(review['quality_blocks'] == [] for review in record['review'].values()))
            for forbidden in ('published_at', 'permalink', 'snapshots', 'metrics', 'engagement_rate'):
                self.assertNotIn(forbidden, record)
        payload = export_state(self.root)
        target = self.root / 'restored'
        restore_state(payload, target)
        self.assertEqual(export_state(target)['sha256'], payload['sha256'])
        restored = Runtime(target / 'public_test')
        try:
            self.assertEqual(production_context(restored), memory['production_quality'])
            self.assertEqual([dict(r) for r in restored.db.execute('SELECT * FROM content_memory ORDER BY id')], before)
        finally:
            restored.close()

    def test_internal_quality_never_becomes_market_history_or_strategy(self):
        self.completed(14)
        memory = context(self.app)
        self.assertEqual(memory['evidence_status'], 'insufficient_data')
        self.assertEqual(memory['history'], [])
        self.assertEqual(memory['strategy_memory'], [])
        self.assertEqual(memory['experiments'], [])
        self.assertEqual(SQLiteMetadataIndex(self.app).search(kind='content'), [])
        self.assertEqual(len(SQLiteMetadataIndex(self.app).search(kind='production_content')), 14)
        for table in ('publish_jobs', 'snapshots', 'strategy_memory', 'experiments'):
            self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0)
        self.assertTrue(self.app.config['publishing_disabled'])
        self.assertFalse(self.app.config['ai_enabled'])

    def test_prompt_examples_are_bounded_but_durable_copies_and_openings_remain_complete(self):
        from learning import recent_copy_openings, copy_history_context
        contents = self.completed(14)
        for i, cid in enumerate(contents):
            for platform in ('douyin', 'xiaohongshu'):
                draft = self.app.latest(cid, platform)['data']
                body = f'第{i+1}项的视线从矩形色块之间穿过' + '木' * 2200 + '。' + '空间的明暗层次与留白形成连续节奏。' * 100
                self.app.add_revision(cid, platform, dict(draft, body=body))
        memory = context(self.app)
        examples = memory['production_quality']['history']
        self.assertLessEqual(sum(len(dump(record).encode('utf-8')) for record in examples), 20000)
        self.assertTrue(all(len(copy['body_excerpt']) <= 500 for r in examples for copy in r['copies'].values()))
        self.assertEqual(len(self.memory_rows()), 14)
        self.assertTrue(all(len(copy['body']) > 500 for r in self.memory_rows()
                            for copy in json.loads(r['data'])['copies'].values()))
        openings = recent_copy_openings(self.app, memory)
        self.assertEqual(len(openings), 14)
        copy_history = copy_history_context(self.app, memory)
        self.assertLessEqual(sum(len(s.encode('utf-8')) for s in copy_history['recent_copy_openings']), 6000)
        self.assertEqual(set(copy_history['recent_copy_opening_hashes']), {digest(s) for s in openings})

    def test_published_prompt_history_is_bounded_without_hiding_real_evidence(self):
        cid = self.completed()[0]
        draft = self.app.latest(cid, 'douyin')['data']
        body = 'Light moves between the colored rectangles. ' * 700
        version = self.app.add_revision(cid, 'douyin', dict(draft, body=body))
        package = self.app.visual_package(cid)
        assets = {a['id']: a['data'] for a in self.app.rows('assets')}
        at = '2026-10-03T04:00:00+00:00'
        with self.app.db:
            cur = self.app.db.execute('''INSERT INTO publish_jobs
                (content_id,platform,account,version,binding,environment,state,due_at,idempotency_key,permalink,published_at)
                VALUES(?,'douyin','mock-account',?,'fixture','mock','published',?,'large-fixture-receipt','mock://published/large',?)''',
                (cid, version, at, at))
            history = {'project_id': 'mock-01', 'source': 'mock', 'topic': '空间',
                       'asset_hashes': [assets[a]['sha256'] for a in package['image_order']],
                       'cover_asset': package['cover_asset']}
            job_id = cur.lastrowid
            self.app.db.execute('INSERT INTO history VALUES(?,?,?)', ('runtime-' + str(job_id), 'douyin', dump(history)))
        memory = context(self.app)
        self.assertLessEqual(sum(len(dump(r).encode('utf-8')) for r in memory['history']), 12000)
        self.assertEqual(memory['history'], [])
        self.assertEqual(memory['evidence_status'], 'available')
        market = json.loads(self.app.db.execute('SELECT data FROM content_memory WHERE id=?', (str(job_id),)).fetchone()[0])
        self.assertEqual(market['body'], body)
        self.assertEqual(len(SQLiteMetadataIndex(self.app).search(kind='content')), 1)
        self.assertEqual(memory['strategy_memory'], [])

    def test_published_market_memory_uses_exact_published_revision_not_later_private_copy(self):
        from learning import sync
        cid = self.completed()[0]
        published = self.app.latest(cid, 'douyin')
        package = self.app.visual_package(cid)
        assets = {a['id']: a['data'] for a in self.app.rows('assets')}
        at = '2026-10-03T04:00:00+00:00'
        with self.app.db:
            cur = self.app.db.execute('''INSERT INTO publish_jobs
                (content_id,platform,account,version,binding,environment,state,due_at,idempotency_key,permalink,published_at)
                VALUES(?,'douyin','mock-account',?,'fixture','mock','published',?,'fixture-receipt','mock://published/1',?)''',
                (cid, published['version'], at, at))
            job_id = cur.lastrowid
            history = {'project_id': 'mock-01', 'source': 'mock', 'topic': '空间',
                       'asset_hashes': [assets[a]['sha256'] for a in package['image_order']],
                       'cover_asset': package['cover_asset'], 'image_order': package['image_order']}
            self.app.db.execute('INSERT INTO history VALUES(?,?,?)', ('runtime-' + str(job_id), 'douyin', dump(history)))
        self.app.add_revision(cid, 'douyin', dict(published['data'], title='尚未发布的新稿', body='这是之后新增的私有修订。'))
        ids = package['asset_ids']
        self.app.finalize_visual_package(cid, dict(package, image_order=list(reversed(ids)), cover_asset=ids[-1]))
        sync(self.app)
        market = json.loads(self.app.db.execute('SELECT data FROM content_memory WHERE id=?', (str(job_id),)).fetchone()[0])
        self.assertEqual(market['title'], published['data']['title'])
        self.assertEqual(market['body'], published['data']['body'])
        self.assertEqual(market['cover_asset'], package['cover_asset'])
        self.assertEqual(market['image_order'], package['image_order'])
        history.pop('image_order')
        with self.app.db:
            self.app.db.execute('UPDATE history SET data=? WHERE id=?', (dump(history), 'runtime-' + str(job_id)))
        sync(self.app)
        market = json.loads(self.app.db.execute('SELECT data FROM content_memory WHERE id=?', (str(job_id),)).fetchone()[0])
        self.assertIsNone(market['image_order'])
        self.assertEqual(market['body'], published['data']['body'])
        self.assertEqual(context(self.app)['history'][0]['data']['body'], published['data']['body'])

    def test_legacy_runtime_without_weekly_tables_is_compatible(self):
        self.assertIsNone(self.app.db.execute("SELECT 1 FROM sqlite_master WHERE name='weekly_slots'").fetchone())
        sync_production(self.app)
        self.assertEqual(production_context(self.app)['history'], [])
        self.assertEqual(context(self.app)['evidence_status'], 'insufficient_data')

    def test_nonterminal_and_missing_final_copy_are_not_recorded(self):
        self.completed(5)
        with self.app.db:
            for ordinal, status in enumerate(('pending', 'recoverable', 'failed')):
                self.app.db.execute('UPDATE weekly_slots SET status=? WHERE ordinal=?', (status, ordinal))
        cid = 'MH-MOCK-04'
        draft = self.app.latest(cid, 'xiaohongshu')['data']
        self.app.add_revision(cid, 'xiaohongshu', dict(draft, body=''))
        with self.app.db:
            self.app.db.execute("DELETE FROM content_visual_packages WHERE content_id='MH-MOCK-05'")
        self.assertIsNone(self.app.visual_package('MH-MOCK-05'))
        self.assertEqual(production_context(self.app)['history'], [])
        self.assertEqual(self.memory_rows(), [])

    def test_terminal_event_writes_memory_before_durable_checkpoint(self):
        cid = self.completed(status='recoverable')[0]
        with self.app.db:
            self.app.db.execute("UPDATE weekly_slots SET status='production_complete'")
            self.app.event('weekly_slot_updated', {'plan_id': 'week-test', 'day': '2026-10-05',
                          'role': 'primary', 'content_id': cid, 'status': 'production_complete'})
            self.assertEqual(len(self.memory_rows()), 1)
        payload = export_state(self.root)
        table = next(t for t in payload['state']['public_mock']['tables'] if t['name'] == 'content_memory')
        self.assertEqual(table['rows'][0]['id'], 'production:' + cid)

    def test_environment_switch_does_not_leak_or_relabel_mock_evidence(self):
        self.completed()
        production_context(self.app)
        before = self.memory_rows()
        self.app.environment = 'production'
        self.assertEqual(context(self.app)['production_quality']['history'], [])
        self.assertEqual(context(self.app)['history'], [])
        self.assertEqual(self.memory_rows(), before)

    def test_mock_fixtures_are_excluded_even_if_environment_is_production(self):
        self.completed()
        with self.app.db:
            self.app.db.execute('UPDATE settings SET value=? WHERE key="environment"', (dump('production'),))
        self.app.environment = 'production'
        self.assertEqual(production_context(self.app)['history'], [])
        self.assertEqual(self.memory_rows(), [])

    def test_production_observations_include_sources_features_and_actual_failure_history(self):
        self.completed(2)
        with self.app.db:
            self.app.event('weekly_slot_auto_recovery', {'plan_id': 'week-test', 'project_id': 'mock-01',
                          'reason': 'invalid_independent_review', 'attempts': 1, 'replacement_count': 0})
            self.app.event('weekly_slot_auto_recovery', {'plan_id': 'other-week', 'project_id': 'mock-01',
                          'reason': 'http_403', 'attempts': 1})
        memory = production_context(self.app)
        self.assertEqual(memory['source_preferences'], {'studio.example': 2})
        self.assertEqual(memory['project_features']['materials:wood'], 2)
        self.assertEqual(memory['failure_patterns'], {'invalid_independent_review': 1})
        self.assertIn('not audience feedback', memory['note'])

    def test_review_lessons_use_actual_results_and_only_internal_quality_categories(self):
        from ai_guardrails import schema as guard_schema
        cid = self.completed()[0]
        guard_schema(self.app)
        mismatch = {'category': 'image_text_mismatch', 'message': 'Rendering described as a photograph.', 'asset_ids': ['mock-01-01']}
        quality = {'category': 'content_quality', 'message': 'Repeated opening.', 'asset_ids': []}
        review = {'approved': False, 'issues': [mismatch, quality,
            {'category': 'rights_pending', 'message': 'Awaiting Owner.', 'asset_ids': []}],
            'reviewed_asset_ids': self.app.visual_package(cid)['asset_ids']}
        with self.app.db:
            for call_id, environment in (('mock-review', 'mock'), ('other-env-review', 'production')):
                self.app.db.execute('''INSERT INTO ai_calls
                    (id,at,environment,provider,model,task,input_hash,state,reserved_tokens)
                    VALUES(?, '2026-10-03T04:00:00+00:00',?,'mock','fixture','review','fixture','completed',0)''',
                    (call_id, environment))
                self.app.db.execute('''INSERT INTO ai_call_admission
                    (call_id,cache_key,content_id,input_version,task_type,trigger_source,manual_override,force_regenerate,
                     estimated_input_tokens,max_output_tokens,max_cost,estimated_cost,result)
                    VALUES(?,'fixture',?,'fixture','ai_review','manual',0,0,0,0,0,0,?)''',
                    (call_id, cid, dump(review)))
        memory = production_context(self.app)
        self.assertEqual(memory['history'][0]['review_findings'], [mismatch, quality])
        self.assertEqual(memory['failure_patterns'], {
            'image_text_mismatch:Rendering described as a photograph.': 1,
            'content_quality:Repeated opening.': 1})
        self.assertEqual(context(self.app)['evidence_status'], 'insufficient_data')

    def test_real_editor_path_receives_internal_quality_and_avoids_prior_openings(self):
        from ai_decision import context as editor_context
        from six_project_production import produce
        self.completed()
        safe_review = {'status': 'needs_approval', 'hard_blocks': []}
        with patch.object(self.app, 'review', return_value=safe_review):
            data = editor_context(self.app)
        record = data['long_term_memory']['production_quality']['history'][0]
        self.assertIn(record['copies']['douyin']['opening'], data['recent_copy_openings'])
        self.assertEqual(data['long_term_memory']['history'], [])
        candidate = next(c for c in data['eligible_projects'] if c['id'] == 'mock-02')
        captured = []
        class EditorCaptured(RuntimeError):
            pass
        def invoke(adapter, task, tier, value, now, instruction, images=None, **options):
            if task == 'editor':
                captured.append(value)
                raise EditorCaptured()
            self.assertEqual(task, 'visual_analysis')
            return {'assets': [{'asset_id': a['id'], 'quality_ok': True, 'project_relevant': True,
                               'description': 'Visible test geometry.'} for a in value['assets']]}, ['isolated-call']
        with patch('six_project_production.prepare_existing'), \
             patch('six_project_production.decision_valid', return_value=False), \
             patch('six_project_production.context', return_value=data), \
             patch('six_project_production.production_candidate', return_value=candidate), \
             patch('six_project_production.ResponsesAdapter', return_value=object()), \
             patch('six_project_production.visuals', return_value=[]), \
             patch('six_project_production.resume_call', side_effect=invoke):
            with self.assertRaises(EditorCaptured):
                produce(self.app, 'mock-02', datetime.now(timezone.utc), auto_approve=False)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]['long_term_memory']['production_quality']['history'], [record])

    def test_discovery_uses_quality_source_counts_without_network_or_relaxed_admission(self):
        from public_assets import collect
        self.completed()
        memory = production_context(self.app)
        self.app.config['public_collection'] = {'enabled': True,
            'sources': ['https://cold.example/projects', 'https://studio.example/projects']}
        scanned = []
        class EmptySource:
            def discover(self, client, source, limit):
                scanned.append(source)
                return []
        with patch('public_assets.source_adapter', return_value=EmptySource()):
            report = collect(self.app, client=SimpleNamespace(bytes=0), production_memory=memory)
        self.assertEqual(scanned, ['https://studio.example/projects', 'https://cold.example/projects'])
        self.assertEqual(report['new_candidates_attempted'], 0)
        self.assertFalse(report['real_publication_allowed'])

    def test_durable_candidate_ranking_uses_memory_after_eligibility_and_history_dedup(self):
        from six_project_production import durable_candidates
        self.completed()
        for pid, host in (('mock-02', 'cold.example'), ('mock-03', 'studio.example')):
            project = next(p['data'] for p in self.app.rows('projects') if p['id'] == pid)
            project.update(source='https://' + host + '/projects/' + pid,
                           architecture_type='house', materials=['wood'])
            with self.app.db:
                self.app.db.execute('UPDATE projects SET data=? WHERE id=?', (dump(project), pid))
        with self.app.db:
            for asset in self.app.rows('assets'):
                if asset['project_id'] in ('mock-01', 'mock-02', 'mock-03'):
                    self.app.db.execute('UPDATE assets SET data=? WHERE id=?',
                        (dump(dict(asset['data'], durable_store='private_github_release_v1')), asset['id']))
        self.assertEqual(durable_candidates(self.app, history_app=self.app), ['mock-03', 'mock-02'])

    def test_replenishment_passes_existing_production_memory_to_discovery(self):
        from weekly_automation import replenish_unique_candidates
        self.completed()
        found = [f'new-{i}' for i in range(14)]
        client = SimpleNamespace(requests=0, MAX_REQUESTS=3, bytes=0, budget=100)
        with patch('weekly_automation.durable_candidates', side_effect=[[], found]), \
             patch('weekly_automation.discover', return_value={'status': 'completed', 'results': []}) as discover, \
             patch('weekly_automation.GitHubReleaseStore', side_effect=AssertionError('No remote store in isolated test')):
            result = replenish_unique_candidates(self.app, self.app, datetime.now(timezone.utc), client=client)
        self.assertEqual(result, found)
        memory = discover.call_args.kwargs['production_memory']
        self.assertEqual(memory['source_preferences'], {'studio.example': 1})
        self.assertEqual(len(memory['history']), 1)

    def test_projection_keeps_internal_learning_separate_from_market_learning(self):
        from control_center import projection
        self.completed(14)
        context(self.app)
        state = export_state(self.root)['state']['public_mock']
        tables = {t['name']: t['rows'] for t in state['tables']}
        with patch('control_center.rows', return_value=(tables, state['configs'], {'kind': 'mock', 'writable': False})):
            view, _ = projection(self.root, source='mock')
        self.assertEqual(len(view['memory']['production_quality']), 14)
        self.assertEqual(view['memory']['content_memory'], [])
        self.assertEqual(view['memory']['strategy_memory'], [])
        self.assertEqual(next(s for s in view['stages'] if s['name'] == 'Learn')['state'], 'empty')


if __name__ == '__main__':
    unittest.main()
