import io
import json
import os
import unittest
from unittest.mock import patch
from raw_response_diagnostic import ObservedResponse,safe_raw
class Reply(io.BytesIO):
    status=200
    headers={'Content-Type':'text/event-stream'}
class RawCaptureTests(unittest.TestCase):
    def test_sse_preserved_before_json_error(self):
        raw=b'event: response.completed\ndata: {"ok":true}\n\n'
        report={}
        with ObservedResponse(Reply(raw),report) as r:
            with self.assertRaises(json.JSONDecodeError):json.loads(r.read(2000001))
        self.assertEqual(report['raw_response_body'],raw.decode());self.assertEqual(report['http_status'],200)
        self.assertEqual(report['content_type'],'text/event-stream');self.assertFalse(report['outer_json_valid'])
    def test_credentials_redacted_in_json_and_sse(self):
        with patch.dict(os.environ,{'AI_API_KEY':'test-key-secret-value'}):
            result=safe_raw(b'event: test\ndata: {"api_key":"unknown-secret", "message":"test-key-secret-value", "Authorization":"Bearer abcdefg"}\n')
            for value in ('unknown-secret','test-key-secret-value','abcdefg'):self.assertNotIn(value,result)
            self.assertIn('event: test',result)
    def test_valid_outer_json_recorded(self):
        report={}
        with ObservedResponse(Reply(b'{"status":"completed","usage":{"input_tokens":3}}'),report) as r:r.read(2000001)
        self.assertTrue(report['outer_json_valid']);self.assertEqual(report['usage']['input_tokens'],3)
