import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from fixtures import init_mock
from pipeline import Runtime
from content_os import dump
from ai_decision import scheduled
from cloud_checkpoint import pack,unpack,initialize,fetch
from cloud_once import cycle


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'production'
        self.app=init_mock(self.root,count=1)
        # Test-only host fixture. Mock-origin assets stay blocked in production.
        with self.app.db:self.app.db.execute('UPDATE settings SET value=? WHERE key="environment"',(dump('production'),))
        self.app.environment='production';self.app.config.update(autonomy='human_approval',ai_enabled=True,publishing_disabled=True)
        self.app.config_path.write_text(json.dumps(self.app.config),encoding='utf-8')
        self.env=patch.dict(os.environ,{},clear=True);self.env.start()
        self.now=datetime.now(timezone.utc)
    def tearDown(self):self.env.stop();self.app.close();self.tmp.cleanup()
    def test_keyless_production_isolated_mock_chain(self):
        scheduled(self.app,self.now)
        report=json.loads((self.root/'ai_runtime_status.json').read_text(encoding='utf-8'))
        self.assertEqual(report['ai_mode'],'mock_test')
        self.assertFalse(report['real_publication_allowed'])
        self.assertEqual(report['queue_days'],14)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0],0)
        child=Runtime(self.root/'ai_test')
        try:
            self.assertEqual(child.environment,'mock')
            self.assertEqual(child.db.execute('SELECT COUNT(*) FROM ai_decisions').fetchone()[0],3)
        finally:child.close()
    def test_partial_live_config_does_not_silently_use_mock(self):
        with patch.dict(os.environ,{'AI_PROVIDER':'openai'}):
            results=scheduled(self.app,self.now)
        self.assertTrue(all(x['state']=='blocked' for x in results))
        self.assertFalse((self.root/'ai_test').exists())
    def test_checkpoint_roundtrip_and_no_backups(self):
        scheduled(self.app,self.now)
        target=Path(self.tmp.name)/'state.zip';pack(self.root,target)
        restored=Path(self.tmp.name)/'restored';unpack(target,restored)
        self.assertTrue((restored/'ai_test/content.sqlite').exists())
        self.assertFalse((restored/'ai_test/backups').exists())
        self.assertFalse((restored/'ai_test/packages').exists())
        with self.assertRaises(ValueError):unpack(target,restored)
    def test_checkpoint_rejects_tampered_file(self):
        path=Path(self.tmp.name)/'bad.zip'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('data','tampered');z.writestr('checkpoint-manifest.json',json.dumps({'data':'wrong'}))
        with self.assertRaises(ValueError):unpack(path,Path(self.tmp.name)/'out')
    def test_cloud_cycle_preserves_publication_prohibition(self):
        result=cycle(self.root)
        self.assertTrue(result['real_publication_disabled'])
        self.assertEqual(result['ai_runtime']['ai_mode'],'mock_test')
    def test_paused_host_does_not_run_ai(self):
        self.app.pause(True);cycle(self.root)
        self.assertFalse((self.root/'ai_test').exists())
    def test_bootstrap_cannot_reset_existing_cloud_state(self):
        class Result:
            returncode=0
            stdout='{"total_count":1}'
        with patch.dict(os.environ,{'GITHUB_REPOSITORY':'owner/repo'}),patch('subprocess.run',return_value=Result()):
            with self.assertRaises(ValueError):initialize('unused','unused')
    def test_production_publish_disabled_before_network_access(self):
        with patch.object(self.app,'adapter',side_effect=AssertionError('network adapter should not be reached')):
            self.app.publish_due(self.now)
    def test_checkpoint_rejects_path_escape(self):
        import hashlib
        path=Path(self.tmp.name)/'escape.zip'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('../escaped','x')
            z.writestr('checkpoint-manifest.json',json.dumps({'../escaped':hashlib.sha256(b'x').hexdigest()}))
        with self.assertRaises(ValueError):unpack(path,Path(self.tmp.name)/'out')
        self.assertFalse((Path(self.tmp.name)/'escaped').exists())
    def test_failed_seed_closes_database(self):
        target=Path(self.tmp.name)/'broken'
        with patch.object(Runtime,'seed',side_effect=ValueError('test failure')):
            with self.assertRaises(ValueError):init_mock(target,count=1)
        database=target/'content.sqlite'
        renamed=target/'closed.sqlite'
        database.rename(renamed)
        self.assertTrue(renamed.exists())

    def test_fetch_uses_creation_time_not_artifact_id(self):
        from types import SimpleNamespace
        inventory={'artifacts':[
            {'id':200,'created_at':'2026-09-16T06:37:00Z','expired':False,'workflow_run':{'id':1}},
            {'id':100,'created_at':'2026-09-16T06:42:00Z','expired':False,'workflow_run':{'id':2}}]}
        with patch.dict(os.environ,{'GITHUB_REPOSITORY':'owner/repo'}),patch('cloud_checkpoint.subprocess.run',side_effect=[SimpleNamespace(returncode=0,stdout=json.dumps(inventory)),SimpleNamespace(returncode=0)]) as calls,patch('cloud_checkpoint.unpack'):
            fetch('unused')
            self.assertEqual(calls.call_args_list[1].args[0][3],'2')


if __name__=='__main__':unittest.main()
