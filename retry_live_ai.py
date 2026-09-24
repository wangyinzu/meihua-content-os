"""Authorized JSON-input fix retry, with sanitized HTTP errors; no payload mutation here."""
import json
import os
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch
from response_diagnostic import sanitize,request_summary
from live_ai_dry_run import execute
from persistence import GitHubBranchStore,export_state
from pipeline import Runtime


def main():
    os.environ['LIVE_AI_RETRY_JSON_FIX']='1'
    root=Path('runtime');captures=[];original=urllib.request.build_opener
    class Capture:
        def __init__(self,opener):self.opener=opener
        def open(self,req,**kwargs):
            # Only Responses requests; GitHub persistence requests are not captured.
            if req.full_url!=os.environ['AI_BASE_URL'].rstrip('/')+'/responses':return self.opener.open(req,**kwargs)
            entry={'request_payload_summary':request_summary(json.loads(req.data)),'endpoint':req.full_url}
            captures.append(entry)
            try:return self.opener.open(req,**kwargs)
            except urllib.error.HTTPError as exc:
                raw=exc.read(2_000_001);entry.update(http_status=exc.code,body_truncated=len(raw)>2_000_000)
                decoded=raw[:2_000_000].decode('utf-8',errors='replace')
                try:body=json.loads(decoded)
                except ValueError:body=decoded
                entry['error_body']=sanitize(body)
                raise
    report=None
    try:
        with patch('urllib.request.build_opener',side_effect=lambda *a,**k:Capture(original(*a,**k))):report=execute(root)
    finally:
        safe=sanitize(captures)
        path=root/'live_ai'/'http_capture.json';path.write_text(json.dumps(safe,ensure_ascii=False,indent=2),encoding='utf-8')
        app=Runtime(root/'live_ai')
        try:
            with app.db:app.event('json_input_fix_http_capture',{'requests':safe,'publishing_enabled':False})
        finally:app.close()
        GitHubBranchStore().save(export_state(root))
        print('SANITIZED_HTTP_CAPTURE')
        print(json.dumps(safe,ensure_ascii=False,indent=2))
    if not report or report.get('status') not in ('production_complete','needs_approval'):raise SystemExit(2)

if __name__=='__main__':main()
