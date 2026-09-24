"""One authorized SSE compatibility dry run; capture raw responses, no request mutation."""
import json
import os
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch
from response_diagnostic import sanitize,request_summary
from raw_response_diagnostic import ObservedResponse,capture_body
from live_ai_dry_run import execute
from persistence import GitHubBranchStore,export_state
from pipeline import Runtime

class CapturedResponse(ObservedResponse):
    @property
    def headers(self):return self.response.headers


def main():
    if os.environ.get('LIVE_AI_RESUME_BUDGET_10')!='1':os.environ['LIVE_AI_RETRY_SSE_FIX']='1'
    root=Path('runtime');captures=[];original=urllib.request.build_opener
    class Capture:
        def __init__(self,opener):self.opener=opener
        def open(self,req,**kwargs):
            if req.full_url!=os.environ['AI_BASE_URL'].rstrip('/')+'/responses':return self.opener.open(req,**kwargs)
            entry={'request_payload_summary':request_summary(json.loads(req.data)),'endpoint':req.full_url}
            captures.append(entry)
            try:return CapturedResponse(self.opener.open(req,**kwargs),entry)
            except urllib.error.HTTPError as exc:
                capture_body(entry,exc,exc.read(2_000_001));raise
    report=None
    try:
        with patch('urllib.request.build_opener',side_effect=lambda *a,**k:Capture(original(*a,**k))):report=execute(root)
    finally:
        safe=sanitize(captures)
        (root/'live_ai'/'sse_http_capture.json').write_text(json.dumps(safe,ensure_ascii=False,indent=2),encoding='utf-8')
        app=Runtime(root/'live_ai')
        try:
            with app.db:app.event('sse_fix_http_capture',{'requests':safe,'publishing_enabled':False})
        finally:app.close()
        GitHubBranchStore().save(export_state(root))
        print('COMPLETE_SANITIZED_RESPONSES')
        print(json.dumps(safe,ensure_ascii=False,indent=2))
    if not report or report.get('status') not in ('production_complete','needs_approval'):raise SystemExit(2)

if __name__=='__main__':main()
