import json
import os
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from fixtures import init_mock
from maintenance import weekly,alerts,import_metrics,approve_strategy
from operations import backup,restore
from provider_contract import ProviderSecrets,official_adapter
from production_entry import preflight


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)/'data'
        self.app=init_mock(self.root,count=2)
        self.now=datetime(2026,9,16,tzinfo=timezone.utc)
    def tearDown(self):
        self.app.close();self.temp.cleanup()
    def test_weekly_once_and_backup_restore(self):
        self.assertTrue(weekly(self.app,self.now))
        self.assertFalse(weekly(self.app,self.now+timedelta(hours=1)))
        restored=restore(backup(self.app),Path(self.temp.name)/'restore')
        self.assertTrue((restored/'weekly'/'2026-W38.json').exists())
    def test_mock_alert_never_sent(self):
        self.app.notify('test','error','test',self.now)
        self.assertEqual(alerts(self.app,self.now,lambda _:self.fail('sent')),0)
    def test_production_alert_dedup_and_redaction(self):
        self.app.environment='production'
        self.app.notify('test','error','SECRET detail',self.now)
        messages=[]
        self.assertEqual(alerts(self.app,self.now,messages.append),1)
        self.assertEqual(alerts(self.app,self.now,messages.append),0)
        self.assertNotIn('SECRET',messages[0])
    def test_unknown_alert_never_retried(self):
        self.app.environment='production';self.app.notify('test','error','test',self.now)
        def fail(_):raise TimeoutError('SECRET')
        self.assertEqual(alerts(self.app,self.now,fail),0)
        self.assertEqual(alerts(self.app,self.now+timedelta(days=1),lambda _:self.fail('duplicate')),0)
        self.assertEqual(self.app.db.execute('SELECT state FROM alert_delivery').fetchone()[0],'unknown')
    def test_confirmed_alert_failure_retries_bounded(self):
        self.app.environment='production';self.app.notify('test','error','test',self.now)
        def fail(_):raise ConnectionRefusedError()
        for i in range(5):alerts(self.app,self.now+timedelta(hours=i*2),fail)
        self.assertEqual(self.app.db.execute('SELECT attempts FROM alert_delivery').fetchone()[0],3)
    def test_default_alert_disabled(self):
        self.app.environment='production';self.app.notify('test','error','test',self.now)
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(alerts(self.app,self.now),0)
    def test_credentials_redacted_and_do_not_enable_adapter(self):
        with patch.dict(os.environ,{'MEIHUA_DOUYIN_ACCESS_TOKEN':'SECRET'}):
            secret=ProviderSecrets.from_environment('douyin')
            self.assertNotIn('SECRET',repr(secret))
            self.assertFalse(official_adapter(self.root,'douyin').capabilities()['publish'])
    def test_production_entry_refuses_mock(self):
        with self.assertRaises(ValueError):preflight(self.root)
    def test_import_rejects_mock(self):
        with self.assertRaises(ValueError):import_metrics(self.app,{},'tester',self.now)
    def test_import_requires_real_receipt(self):
        self.app.environment='production'
        with self.assertRaises(ValueError):import_metrics(self.app,{'job_id':999},'tester',self.now)
    def test_strategy_requires_qualified_samples(self):
        weekly(self.app,self.now)
        row=self.app.db.execute('SELECT id FROM strategies').fetchone()
        with self.assertRaises(ValueError):approve_strategy(self.app,row[0],'tester',self.now)


if __name__=='__main__':unittest.main()
