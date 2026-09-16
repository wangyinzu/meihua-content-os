"""One authorized diagnostic request; original transport/payload remain unchanged."""
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch
from content_os import digest
from ai_decision import context, POLICY
from live_ai_dry_run import initialize
from model_adapter import ResponsesAdapter, AIUnavailable, schema
from persistence import GitHubBranchStore, export_state


def sanitize(value):
    secrets = [v for k,v in os.environ.items() if len(v)>=6 and any(x in k.upper() for x in ('SECRET','TOKEN','PASSWORD','API_KEY','AUTHORIZATION'))]
    def text(s):
        for secret in sorted(secrets,key=len,reverse=True):
            s=s.replace(secret,'[REDACTED]')
        s=re.sub(r'(?i)Bearer\s+[^\s"\\,<>]+','Bearer [REDACTED]',s)
        s=re.sub(r'\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_\-]+','[REDACTED]',s)
        s=re.sub(r'(?i)((?:authorization|api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*)[^\s,;<>]+',r'\1[REDACTED]',s)
        return s
    def walk(v):
        if isinstance(v,dict):
            return {text(str(k)):('[REDACTED]' if any(x in str(k).lower() for x in ('authorization','api_key','api-key','password','cookie','secret','access_token')) else walk(xv)) for k,xv in v.items()}
        if isinstance(v,list):return [walk(x) for x in v]
        if isinstance(v,str):return text(v)
        return v
    return walk(value)


def request_summary(payload):
    result={k:v for k,v in payload.items() if k not in ('instructions','input')}
    instruction=payload.get('instructions','')
    result['instructions']={'type':'string','utf8_bytes':len(instruction.encode()),'sha256':digest(instruction),'contains_JSON': 'json' in instruction.lower()}
    result['input']=[{'role':m.get('role'),'content':[{'type':b.get('type'),'utf8_bytes':len(b.get('text','').encode())} for b in m.get('content',[])]} for m in payload.get('input',[])]
    return result


def execute():
    root=Path('runtime');app=initialize(root);schema(app)
    report={'diagnostic_only':True,'real_publishing_enabled':False,'retry':0,'fallback':False}
    try:
        if app.setting('responses_400_diagnostic_attempted'):raise AIUnavailable('diagnostic_already_attempted')
        prior=app.db.execute('SELECT * FROM ai_calls WHERE id=?',('d0aa9f7880e9491b9d5fe67fdd7e7914',)).fetchone()
        if not prior or prior['error_code']!='http_400':raise AIUnavailable('expected_prior_failure_missing')
        data=context(app)
        report['context_matches_previous']=digest(data)==prior['input_hash']
        report['context_note']='Current restored context; original full context was not retained. API fields and instruction unchanged.'
        with app.db:
            app.db.execute('INSERT INTO settings VALUES(?,?)',('responses_400_diagnostic_attempted','true'))
        app.ai_call_options={'manual_override':True,'trigger_source':'manual','content_id':'MH-VILLA-DR','force_regenerate':True}
        adapter=ResponsesAdapter(app)
        if adapter.config['maximum_attempts']!=1 or not adapter.config.get('primary_only'):raise AIUnavailable('diagnostic_requires_single_primary_attempt')
        original=urllib.request.build_opener
        class Capture:
            def __init__(self,opener):self.opener=opener
            def open(self,req,**kwargs):
                report['request_payload_summary']=request_summary(json.loads(req.data))
                report['endpoint']=req.full_url
                try:return self.opener.open(req,**kwargs)
                except urllib.error.HTTPError as exc:
                    raw=exc.read(2_000_001)
                    report['http_status']=exc.code
                    report['body_truncated']=len(raw)>2_000_000
                    decoded=raw[:2_000_000].decode('utf-8',errors='replace')
                    try:body=json.loads(decoded)
                    except ValueError:body=decoded
                    report['error_body']=sanitize(body)
                    raise
        with patch('urllib.request.build_opener',side_effect=lambda *a,**k:Capture(original(*a,**k))):
            adapter.call('screen','fast',data,datetime.now(timezone.utc),POLICY+' Return ranked_ids (eligible project IDs only), reason, imbalance and repetitive_topics.')
        report['result']='request_succeeded_diagnostic_stopped_no_pipeline'
    except Exception as exc:
        report['result']='stopped'
        report['reason']=str(exc) if isinstance(exc,AIUnavailable) else type(exc).__name__
    finally:
        report=sanitize(report)
        (app.root/'response_diagnostic.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        with app.db:app.event('responses_400_diagnostic',report)
        app.close()
        GitHubBranchStore().save(export_state(root))
        print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':execute()

