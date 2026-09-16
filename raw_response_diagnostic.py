"""One authorized request; capture sanitized response before the existing JSON parser."""
import json
import os
import re
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from response_diagnostic import sanitize,request_summary
from live_ai_dry_run import initialize
from ai_decision import context,POLICY
from cloud_v1 import hydrate
from content_os import digest
from model_adapter import ResponsesAdapter,AIUnavailable,schema
from persistence import GitHubBranchStore,export_state


def safe_raw(raw):
    text=raw.decode('utf-8',errors='replace')
    # Preserve body formatting and event-stream framing while removing credential fields.
    text=re.sub(r'(?i)("(?:authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|cookie|set-cookie)"\s*:\s*)"(?:\\.|[^"\\])*"',r'\1"[REDACTED]"',text)
    return sanitize(text)


def capture_body(report,response,raw):
    report['http_status']=getattr(response,'status',None) or getattr(response,'code',None)
    report['content_type']=sanitize(response.headers.get('Content-Type',''))
    report['body_bytes_read']=len(raw)
    report['body_truncated']=len(raw)>2_000_000
    report['raw_response_body']=safe_raw(raw)
    try:
        parsed=json.loads(raw)
        report['outer_json_valid']=True
        report['outer_json_type']=type(parsed).__name__
        if isinstance(parsed,dict):
            report['response_status']=parsed.get('status')
            report['usage']=sanitize(parsed.get('usage'))
    except (ValueError,UnicodeError) as exc:
        report['outer_json_valid']=False
        report['parse_error_type']=type(exc).__name__
        if isinstance(exc,json.JSONDecodeError):
            report['parse_error']={'message':exc.msg,'line':exc.lineno,'column':exc.colno,'position':exc.pos}


class ObservedResponse:
    def __init__(self,response,report):self.response=response;self.report=report
    def __enter__(self):self.response.__enter__();return self
    def __exit__(self,*args):return self.response.__exit__(*args)
    def read(self,n):
        raw=self.response.read(n)
        capture_body(self.report,self.response,raw)
        return raw  # Original bytes passed unchanged to the original parser.


def execute():
    root=Path('runtime');app=initialize(root);schema(app)
    report={'diagnostic_only':True,'real_publishing_enabled':False,'automatic_retries':0,'fallback':False,'requests_sent':0}
    try:
        if app.setting('raw_response_diagnostic_attempted'):raise AIUnavailable('diagnostic_already_attempted')
        prior=app.db.execute('SELECT * FROM ai_calls WHERE id=?',('dd485a0ddb4a4a08ba75da73633be4a9',)).fetchone()
        if not prior or prior['error_code']!='invalid_model_json':raise AIUnavailable('expected_prior_failure_missing')
        hydrate(app)
        data=context(app)
        report['context_matches_previous']=digest(data)==prior['input_hash']
        if not report['context_matches_previous']:raise AIUnavailable('context_changed_no_request_sent')
        with app.db:app.db.execute('INSERT INTO settings VALUES(?,?)',('raw_response_diagnostic_attempted','true'))
        app.ai_call_options={'manual_override':True,'trigger_source':'manual','content_id':'MH-VILLA-DR','force_regenerate':True}
        adapter=ResponsesAdapter(app)
        if adapter.config['maximum_attempts']!=1 or not adapter.config.get('primary_only'):raise AIUnavailable('diagnostic_requires_single_primary_attempt')
        original=urllib.request.build_opener
        class Capture:
            def __init__(self,opener):self.opener=opener
            def open(self,req,**kwargs):
                if report['requests_sent']!=0:raise AIUnavailable('diagnostic_one_request_only')
                report['request_payload_summary']=request_summary(json.loads(req.data))
                report['endpoint']=req.full_url;report['requests_sent']+=1
                try:return ObservedResponse(self.opener.open(req,**kwargs),report)
                except urllib.error.HTTPError as exc:
                    capture_body(report,exc,exc.read(2_000_001));raise
        with patch('urllib.request.build_opener',side_effect=lambda *a,**k:Capture(original(*a,**k))):
            adapter.call('screen','fast',data,datetime.now(timezone.utc),POLICY+' Return ranked_ids (eligible project IDs only), reason, imbalance and repetitive_topics.')
        report['result']='request_parsed_diagnostic_stopped_no_pipeline'
    except Exception as exc:
        report['result']='stopped'
        report['reason']=str(exc) if isinstance(exc,AIUnavailable) else type(exc).__name__
    finally:
        report['latest_call']=dict(app.db.execute('SELECT * FROM ai_calls ORDER BY at DESC LIMIT 1').fetchone())
        report=sanitize(report)
        (app.root/'raw_response_diagnostic.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        (app.root/'raw_response_sanitized.txt').write_text(report.get('raw_response_body','NO RESPONSE CAPTURED'),encoding='utf-8')
        with app.db:app.event('raw_response_diagnostic',report)
        app.close();GitHubBranchStore().save(export_state(root))
        print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':execute()
