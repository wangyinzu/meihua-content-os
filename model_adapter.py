"""Responses API transport, durable usage reservations and bounded model failover."""
import json
import math
import os
import re
import ssl
import time
import uuid
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from datetime import datetime,timedelta,timezone
from email.utils import parsedate_to_datetime
from content_os import dump, digest
from pipeline import iso
from upstream_errors import SupplierUpstreamError, is_upstream_failure, classify_id_mismatch


class AIUnavailable(RuntimeError):
    def __init__(self,message,cause_type=None):
        super().__init__(message);self.cause_type=cause_type

class AIBudgetExceeded(AIUnavailable): pass
SHANGHAI=timezone(timedelta(hours=8),'Asia/Shanghai')


def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS ai_calls(id TEXT PRIMARY KEY,at TEXT NOT NULL,environment TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,task TEXT NOT NULL,input_hash TEXT NOT NULL,state TEXT NOT NULL,input_tokens INTEGER,output_tokens INTEGER,cost REAL,reserved_tokens INTEGER NOT NULL,reserved_cost REAL,error_code TEXT,budget_cost REAL,run_id TEXT,slot_key TEXT,total_tokens INTEGER,cached_tokens INTEGER);
    CREATE TABLE IF NOT EXISTS ai_decisions(id TEXT PRIMARY KEY,at TEXT NOT NULL,environment TEXT NOT NULL,task TEXT NOT NULL,input_hash TEXT NOT NULL,input_refs TEXT NOT NULL,result TEXT NOT NULL,call_ids TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS ai_runs(key TEXT PRIMARY KEY,at TEXT NOT NULL,state TEXT NOT NULL,decision_id TEXT,error_code TEXT);
    CREATE TABLE IF NOT EXISTS ai_call_details(call_id TEXT PRIMARY KEY,base_url TEXT NOT NULL,reasoning_effort TEXT,reasoning_tokens INTEGER,latency_ms INTEGER,attempt INTEGER NOT NULL,fallback INTEGER NOT NULL,cost_source TEXT,response_id TEXT);
    ''')
    columns={r['name'] for r in app.db.execute('PRAGMA table_info(ai_calls)')}
    for name,kind in (('budget_cost','REAL'),('run_id','TEXT'),('slot_key','TEXT'),('total_tokens','INTEGER'),('cached_tokens','INTEGER')):
        if name not in columns:app.db.execute(f'ALTER TABLE ai_calls ADD COLUMN {name} {kind}')
    if 'error_detail' not in {r['name'] for r in app.db.execute('PRAGMA table_info(ai_call_details)')}:
        app.db.execute('ALTER TABLE ai_call_details ADD COLUMN error_detail TEXT')
    with app.db:
        app.db.execute('''UPDATE ai_calls SET budget_cost=reserved_cost,reserved_cost=NULL
            WHERE cost IS NULL AND reserved_cost IS NOT NULL
              AND (state='completed' OR id IN (SELECT call_id FROM ai_call_details WHERE cost_source IS NOT NULL))''')


def settings(app):
    config = {'daily_tokens': 100000, 'weekly_tokens': 500000, 'daily_cost': None,
              'weekly_cost': None, 'safety_reserve': .25, 'warning_ratio': .8,
              'per_run_tokens':100000,'per_slot_tokens':1000000,'per_run_call_limit':30,
              'per_hour_call_limit':10,'per_day_call_limit':30,
              'per_slot_call_limit':15,'weekly_call_limit':210,'emergency_usd_cap':130,
              'per_call_token_caps':{},
              'reasoning_effort':{'fast':'medium','main':'medium','reasoning':'medium'},
              'max_output_tokens': 4000, 'max_input_bytes': 100000,
              'image_token_reserve': 10000, 'timeout_seconds': 180,
              'maximum_attempts': 2, 'prices_per_million': {}, 'max_images': 12}
    path = app.root / 'ai_config.json'
    if path.exists(): config.update(json.loads(path.read_text(encoding='utf-8')))
    timeout=os.environ.get('AI_REQUEST_TIMEOUT_SECONDS')
    if timeout is not None:
        try:config['timeout_seconds']=int(timeout)
        except ValueError:raise AIUnavailable('invalid_ai_limits') from None
    effort=config.setdefault('reasoning_effort',{})
    for tier in ('fast','main','reasoning'):
        override=os.environ.get('AI_REASONING_EFFORT_'+tier.upper())
        if override:effort[tier]=override
    if not 1 <= config['maximum_attempts'] <= 3 or not 1 <= config['timeout_seconds'] <= 180:
        raise AIUnavailable('invalid_ai_limits')
    if not 0 < config['safety_reserve'] < .5 or not 0 < config['warning_ratio'] < 1:
        raise AIUnavailable('invalid_ai_reserve')
    for key in ('daily_tokens','weekly_tokens','max_output_tokens','max_input_bytes','image_token_reserve','max_images'):
        if type(config[key]) is not int or config[key] <= 0: raise AIUnavailable('invalid_ai_limits')
    for key in ('daily_cost','weekly_cost'):
        if config[key] is not None and (type(config[key]) not in (int,float) or not math.isfinite(config[key]) or config[key] <= 0):raise AIUnavailable('invalid_ai_budget')
    return config


def usage(app, now):
    schema(app)
    result = {}
    local=now.astimezone(SHANGHAI);day_start=local.replace(hour=0,minute=0,second=0,microsecond=0)
    for name,start in [('day',day_start.astimezone(timezone.utc)),
                       ('week',(day_start-timedelta(days=local.weekday())).astimezone(timezone.utc))]:
        rows = [dict(r) for r in app.db.execute('SELECT c.provider,c.model,c.task,COUNT(*) calls,SUM(c.input_tokens) input_tokens,SUM(c.output_tokens) output_tokens,SUM(c.total_tokens) reported_total_tokens,SUM(c.cached_tokens) cached_tokens,SUM(COALESCE(c.total_tokens,c.input_tokens+c.output_tokens,c.reserved_tokens)) budget_tokens,SUM(c.cost) known_cost,SUM(CASE WHEN d.cost_source="provider_reported_usd" THEN c.cost ELSE 0 END) actual_cost,SUM(CASE WHEN d.cost_source="configured_rate_estimate" THEN c.cost ELSE COALESCE(c.budget_cost,c.reserved_cost,0) END) estimated_or_reserved_cost,SUM(COALESCE(c.cost,c.budget_cost,c.reserved_cost,0)) budget_cost,SUM(CASE WHEN c.cost IS NULL THEN 1 ELSE 0 END) unknown_cost_calls FROM ai_calls c LEFT JOIN ai_call_details d ON d.call_id=c.id WHERE c.at>=? AND c.environment=? GROUP BY c.provider,c.model,c.task',(iso(start),app.environment))]
        result[name] = {'groups':rows,'budget_tokens':sum(r['budget_tokens'] or 0 for r in rows),
                        'budget_cost':sum(r['budget_cost'] or 0 for r in rows),
                        'unknown_cost_calls':sum(r['unknown_cost_calls'] for r in rows)}
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): raise AIUnavailable('redirect_rejected')


def redact_error(value):
    if isinstance(value,dict):
        return {str(k):('[redacted]' if re.search(r'(?i)authorization|api.?key|(?:access|refresh|auth|api|id|session)[_-]?token|password|secret|cookie',str(k)) or str(k).lower()=='token'
                       else '[omitted]' if str(k).lower() in ('request','input','messages','instructions','prompt')
                       else redact_error(v)) for k,v in value.items()}
    if isinstance(value,list):return [redact_error(v) for v in value]
    if not isinstance(value,str):return value
    for name,secret in os.environ.items():
        if re.search(r'(API_KEY|TOKEN|SECRET|PASSWORD)$',name) and secret:value=value.replace(secret,'[redacted]')
    return re.sub(r'(?i)Bearer\s+[^\s"\\,<>]+|(?:sk-|ghp_|github_pat_)[\w-]+','[redacted]',value)


def classify_429(detail):
    fields=' '.join(str(detail.get(k,'')) for k in ('code','type','message')).lower()
    codes={str(detail.get(k,'')).lower() for k in ('code','type')}
    for code in ('insufficient_quota','billing_hard_limit_reached','billing_not_active','account_quota_exceeded'):
        if code in codes:return {'kind':'hard_quota','basis':code}
    for kind,pattern in (('tpm',r'tokens per (?:min|minute)|\btpm\b|token.?rate.?limit'),
                         ('rpm',r'requests per (?:min|minute)|\brpm\b|request.?rate.?limit'),
                         ('concurrency',r'concurrent|concurrency|并发'),
                         ('model_limit',r'model.?limit|model.?rate.?limit')):
        if re.search(pattern,fields):return {'kind':kind,'basis':'provider_error'}
    headers=detail.get('rate_limit_headers',{})
    for kind,suffix in (('tpm','tokens'),('rpm','requests')):
        if headers.get('x-ratelimit-remaining-'+suffix)=='0':return {'kind':kind,'basis':'provider_remaining_header'}
    return {'kind':'rate_limit_unknown','basis':'http_429_without_specific_limit'}


def http_error_detail(exc):
    detail={'http_status':exc.code}
    try:
        raw=exc.read(16385);text=raw[:16384].decode('utf-8','replace')
        try:body=json.loads(text)
        except ValueError:body=text
        if exc.code==429:detail.update(body=redact_error(body),body_truncated=len(raw)>16384)
        error=body.get('error',{}) if isinstance(body,dict) else {}
        if isinstance(error,dict):
            for field in ('code','type','message'):
                value=error.get(field)
                if not isinstance(value,str):continue
                detail[field]=redact_error(value)[:500]
    except (AttributeError,ValueError,TypeError,OSError):pass
    retry_after=(exc.headers or {}).get('Retry-After','')
    if retry_after.isascii() and retry_after.isdigit() and len(retry_after)<=5:
        detail['retry_after_seconds']=int(retry_after)
    elif retry_after:
        try:detail['retry_after_seconds']=max(0,math.ceil((parsedate_to_datetime(retry_after)-datetime.now(timezone.utc)).total_seconds()))
        except (ValueError,TypeError,OverflowError):pass
    else:
        try:
            milliseconds=float((exc.headers or {}).get('retry-after-ms',(exc.headers or {}).get('x-ms-retry-after-ms','')))
            if math.isfinite(milliseconds) and milliseconds>=0:detail['retry_after_seconds']=math.ceil(milliseconds/1000)
        except (ValueError,TypeError):pass
    if exc.code==429:
        detail['received_at']=iso(datetime.now(timezone.utc))
        detail['rate_limit_headers']={str(k).lower():redact_error(str(v))[:500] for k,v in (exc.headers or {}).items()
            if re.match(r'(?i)^(?:x-|x-ms-)?ratelimit-(?:limit|remaining|reset)(?:-requests|-tokens|-rpm|-tpm|-concurrency)?$',str(k))
            or str(k).lower() in ('retry-after','retry-after-ms','x-ms-retry-after-ms','x-request-id','request-id')}
        detail['classification']=classify_429(detail)
    return detail


def request_rate_context(app,cid,model,admission,reserve):
    now=datetime.now(timezone.utc)
    rows=app.db.execute('SELECT id,at,reserved_tokens,input_tokens,total_tokens,state,run_id FROM ai_calls WHERE environment=? AND at>=? ORDER BY at',
                       (app.environment,iso(now-timedelta(minutes=1)))).fetchall()
    prior=app.db.execute('SELECT at FROM ai_calls WHERE environment=? AND id<>? ORDER BY at DESC LIMIT 1',(app.environment,cid)).fetchone()
    return {'model':model,'estimated_input_tokens':admission.get('estimated_input_tokens') if admission else None,
            'max_output_tokens':admission.get('max_output_tokens') if admission else None,'estimated_total_tokens':reserve,
            'observed_requests_last_60s':len(rows),'estimated_reserved_tokens_last_60s':sum(r['reserved_tokens'] for r in rows),
            'reported_total_tokens_last_60s':sum(r['total_tokens'] or 0 for r in rows),
            'seconds_since_previous_request':round((now-datetime.fromisoformat(prior['at'])).total_seconds(),3) if prior else None,
            'current_process_concurrency':1,
            'inflight_records_current_run':sum(r['state']=='inflight' and r['run_id']==app.ai_run_id for r in rows),
            'observation_scope':'local environment ledger; account-wide RPM/TPM/concurrency unknown'}


class ResponsesAdapter:
    def __init__(self, app, transport=None, sleeper=time.sleep):
        self.app=app;self.transport=transport or self._request;self.sleep=sleeper
        self.app.ai_run_id=getattr(self.app,'ai_run_id',None) or os.environ.get('GITHUB_RUN_ID') or f'local-{uuid.uuid4().hex}'
        self.config=settings(app);schema(app)

    def _request(self, model, instruction, context, images):
        from cloud_control_gate import admit
        try:
            if os.environ.get('CONTENT_OS_CONTROL_GATE')=='required': admit(ai=True)
        except RuntimeError as e: raise AIUnavailable(str(e)) from None
        base=os.environ.get('AI_BASE_URL','').rstrip('/')
        parts=urlsplit(base)
        if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise AIUnavailable('invalid_https_base_url')
        key=os.environ.get('AI_API_KEY','')
        if not key: raise AIUnavailable('pending_ai_credentials')
        blocks=[{'type':'input_text','text':'Return one JSON object.\n'+dump(context)}]+images
        payload={'model':model,'store':False,'instructions':instruction,
                 'input':[{'role':'user','content':blocks}],
                 'text':{'format':{'type':'json_object'}},
                 'max_output_tokens':self.config['max_output_tokens']}
        effort=getattr(self,'request_reasoning_effort',None)
        if effort:payload['reasoning']={'effort':effort}
        req=urllib.request.Request(base+'/responses',data=dump(payload).encode(),
                                   headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},method='POST')
        opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        with opener.open(req,timeout=self.config['timeout_seconds']) as response:
            content_type=response.headers.get("Content-Type", "")
            raw=response.read(2_000_001)
        if len(raw)>2_000_000:raise AIUnavailable('response_too_large')
        from responses_decoder import decode_response
        try:
            return decode_response(raw,content_type)
        except ValueError as exc:
            if classify_id_mismatch(raw,content_type,exc):
                raise SupplierUpstreamError() from None
            raise

    def call(self, task, tier, context, now, instruction, images=None, critical=False, **options):
        images=images or []
        provider=os.environ.get('AI_PROVIDER','')
        if provider not in ('openai','openai_compatible'):raise AIUnavailable('pending_ai_provider')
        primary=os.environ.get('MODEL_'+tier.upper(),'')
        if not primary:raise AIUnavailable('pending_ai_model')
        admission=None
        if self.app.environment=='production':
            from ai_guardrails import plan,cached,ALIASES,GuardBlocked
            opts=dict(getattr(self.app,'ai_call_options',{}));opts.update(options)
            try:
                admission=plan(self.app,ALIASES.get(task,task),tier,provider,primary,instruction,context,images,self.config,opts)
                if opts.get('force_regenerate'):
                    retries=self.app.db.execute('SELECT c.state,c.error_code FROM ai_call_admission a JOIN ai_calls c ON c.id=a.call_id WHERE a.cache_key=? AND c.run_id=? ORDER BY c.at DESC',
                        (admission['cache_key'],admission['run_id'])).fetchall()
                    if len(retries)>=3 and retries[0]['state']=='failed' and retries[0]['error_code']=='http_429':
                        raise AIUnavailable('transient_resume_attempts_exhausted')
                reuse=cached(self.app,admission)
                if reuse:return reuse
                if opts.get('cache_only'):raise AIUnavailable('required_cached_result_missing_or_changed')
            except GuardBlocked as e:raise AIUnavailable(str(e)) from None
            self.config['max_output_tokens']=admission['max_output_tokens']
            now=admission['now']
        raw=dump(context)
        image_count=sum(x.get('type')=='input_image' for x in images)
        if len(raw.encode())>self.config['max_input_bytes'] or image_count>self.config['max_images']:
            raise AIUnavailable('context_limit_exceeded')
        summary=usage(self.app,now)
        near_budget=any(summary[p]['budget_tokens']>=self.config['daily_tokens' if p=='day' else 'weekly_tokens']*self.config['warning_ratio']*(1-self.config['safety_reserve']) or
                        (self.config['daily_cost' if p=='day' else 'weekly_cost'] is not None and summary[p]['budget_cost']>=self.config['daily_cost' if p=='day' else 'weekly_cost']*self.config['warning_ratio']*(1-self.config['safety_reserve'])) for p in ('day','week'))
        if near_budget:self.app.notify('ai_budget_warning','warning','AI用量接近预算；降低非关键任务模型档位，保留独立审核')
        if not critical and near_budget and not admission:
            primary=os.environ.get('MODEL_FAST','') or primary
        models=[primary]+[x.strip() for x in os.environ.get('MODEL_'+tier.upper()+'_FALLBACK','').split(',') if x.strip()]
        if self.config.get('primary_only'):models=[primary]
        call_ids=[]
        attempt_limit=getattr(self,'upstream_attempt_limit',3)
        if type(attempt_limit) is not int or not 1<=attempt_limit<=3:raise AIUnavailable('invalid_upstream_attempt_limit')
        upstream_retries=0;upstream_model=None;rate_limit_model=None
        for attempt in range(max(self.config['maximum_attempts'],3)):
            model=rate_limit_model or upstream_model or models[min(attempt,len(models)-1)]
            rate_limit_model=None
            if attempt and admission:
                # Re-evaluate time, token and cost limits after every backoff.
                try:
                    admission=plan(self.app,ALIASES.get(task,task),tier,provider,model,instruction,context,images,self.config,opts)
                except GuardBlocked as e:raise AIUnavailable(str(e)) from None
                self.config['max_output_tokens']=admission['max_output_tokens']
                now=admission['now']
            reserve=len(raw.encode())+len(instruction.encode())+image_count*self.config['image_token_reserve']+self.config['max_output_tokens']
            price=self.config['prices_per_million'].get(model)
            if price and any(type(price.get(k)) not in (int,float) or not math.isfinite(price[k]) or price[k]<0 for k in ('input','output')):raise AIUnavailable('invalid_ai_price')
            reserve_cost=reserve*max(price['input'],price['output'])/1e6 if price else None
            if admission:
                reserve=admission['estimated_input_tokens']+admission['max_output_tokens']
                reserve_cost=admission['estimated_cost']
            cid=uuid.uuid4().hex
            # Reserve before the request; crashes and unknown outcomes retain reservation.
            try:
                self.app.db.execute('BEGIN IMMEDIATE')
                if admission:
                    from ai_guardrails import check_budget,reserve as guard_reserve
                    check_budget(self.app,admission,self.config)
                    guard_reserve(self.app,cid,admission)
                else:
                    for period in ('day','week'):
                        stat=usage_totals(self.app,now,period)
                        token_limit=self.config['daily_tokens' if period=='day' else 'weekly_tokens']
                        if stat[0]+reserve>token_limit:raise AIBudgetExceeded('token_budget_'+period)
                    usd=self.app.db.execute('SELECT COALESCE(SUM(COALESCE(cost,budget_cost,reserved_cost,0)),0) FROM ai_calls WHERE environment=? AND run_id=?',(self.app.environment,self.app.ai_run_id)).fetchone()[0]
                    if usd+(reserve_cost or 0)>self.config['emergency_usd_cap']:raise AIBudgetExceeded('emergency_usd_cap')
                run_id=admission.get('run_id') if admission else getattr(self.app,'ai_run_id',None)
                slot_key=admission.get('slot_key') if admission else None
                self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,input_tokens,output_tokens,cost,reserved_tokens,reserved_cost,error_code,budget_cost,run_id,slot_key,total_tokens,cached_tokens) VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL,?,?,NULL,NULL,?,?,NULL,NULL)',(cid,iso(now),self.app.environment,provider,model,task,digest(context),'inflight',reserve,reserve_cost,run_id,slot_key))
                self.app.db.commit()
            except Exception as exc:
                self.app.db.rollback()
                if admission and isinstance(exc,GuardBlocked):
                    from ai_guardrails import log_guard_event
                    log_guard_event(self.app,admission['task_type'],str(exc),self.config)
                raise
            call_ids.append(cid)
            effort=self.config.get('reasoning_effort',{}).get(tier)
            self.request_reasoning_effort=effort
            # Omit unsafe URL components from telemetry; transport validates URL.
            parts=urlsplit(os.environ.get('AI_BASE_URL',''))
            safe_base=(parts.scheme+'://'+(parts.hostname or '')+parts.path) if not parts.username and not parts.password else '[invalid]'
            with self.app.db:self.app.db.execute('INSERT INTO ai_call_details(call_id,base_url,reasoning_effort,attempt,fallback) VALUES(?,?,?,?,?)',(cid,safe_base,effort,attempt+1,int(model!=primary)))
            request_context=request_rate_context(self.app,cid,model,admission,reserve)
            started=time.monotonic()
            try:
                result=self.transport(model,instruction,context,images)
                elapsed=round((time.monotonic()-started)*1000)
                u=result.get('usage') or {};it=u.get('input_tokens');ot=u.get('output_tokens')
                total=u.get('total_tokens');cached=(u.get('input_tokens_details') or {}).get('cached_tokens')
                if type(it) is not int or it<0:it=None
                if type(ot) is not int or ot<0:ot=None
                if type(total) is not int or total<0:total=None
                if type(cached) is not int or cached<0:cached=None
                cost=(it*price['input']+ot*price['output'])/1e6 if price and it is not None else None
                cost_source='configured_rate_estimate' if cost is not None else 'conservative_reservation_ceiling'
                billed=result.get('cost_usd')
                if type(billed) in (int,float) and math.isfinite(billed) and billed>=0:
                    cost=billed;cost_source='provider_reported_usd'
                rt=(u.get('output_tokens_details') or {}).get('reasoning_tokens')
                if type(rt) is not int or rt<0:rt=None
                with self.app.db:self.app.db.execute('UPDATE ai_call_details SET reasoning_tokens=?,latency_ms=?,cost_source=? WHERE call_id=?',(rt,elapsed,cost_source,cid))
                with self.app.db:self.app.db.execute('UPDATE ai_calls SET state="received",input_tokens=?,output_tokens=?,total_tokens=?,cached_tokens=?,cost=?,budget_cost=CASE WHEN ? IS NULL THEN reserved_cost ELSE NULL END,reserved_cost=NULL WHERE id=?',(it,ot,total,cached,cost,cost,cid))
                if admission and cost is not None:
                    from ai_guardrails import log_guard_event
                    spent=self.app.db.execute('SELECT COALESCE(SUM(COALESCE(cost,budget_cost,reserved_cost,0)),0) FROM ai_calls WHERE environment=? AND run_id=?',(self.app.environment,admission['run_id'])).fetchone()[0]
                    if spent>self.config.get('emergency_usd_cap',130):
                        log_guard_event(self.app,admission['task_type'],'emergency_usd_cap',self.config)
                        raise AIUnavailable('emergency_usd_cap')
                if admission and ((it is not None and it>admission['estimated_input_tokens']) or (ot is not None and ot>admission['max_output_tokens']) or (admission['per_call_token_limit'] is not None and total is not None and total>admission['per_call_token_limit'])):raise AIUnavailable('returned_usage_exceeds_token_guard')
                if is_upstream_failure(result):raise SupplierUpstreamError()
                if result.get('status')!='completed':raise AIUnavailable('model_response_incomplete')
                text=''.join(c.get('text','') for item in result.get('output',[]) if item.get('type')=='message' for c in item.get('content',[]) if c.get('type')=='output_text')
                if os.environ.get('AI_API_KEY') and os.environ['AI_API_KEY'] in text:raise AIUnavailable('secret_echo_rejected')
                value=json.loads(text)
                if not isinstance(value,dict):raise AIUnavailable('invalid_model_json')
                with self.app.db:self.app.db.execute('UPDATE ai_calls SET state="completed" WHERE id=?',(cid,))
                if admission:
                    with self.app.db:self.app.db.execute('UPDATE ai_call_admission SET result=? WHERE call_id=?',(dump(value),cid))
                return value,call_ids
            except Exception as exc:
                with self.app.db:self.app.db.execute('UPDATE ai_call_details SET latency_ms=? WHERE call_id=?',(round((time.monotonic()-started)*1000),cid))
                error_detail=None
                if isinstance(exc,urllib.error.HTTPError):
                    error_detail=http_error_detail(exc)
                    if exc.code==429:error_detail['request']=request_context
                code='upstream_error' if isinstance(exc,SupplierUpstreamError) else (str(exc) if isinstance(exc,AIUnavailable) and str(exc) else (('http_'+str(exc.code)) if isinstance(exc,urllib.error.HTTPError) else ('invalid_model_json' if isinstance(exc,(ValueError,TypeError)) else type(exc).__name__)))
                limited=isinstance(exc,urllib.error.HTTPError) and exc.code==429
                hard_quota=limited and error_detail['classification']['kind']=='hard_quota'
                if hard_quota:code='provider_hard_quota:'+error_detail['classification']['basis']
                not_sent=isinstance(exc,AIUnavailable) and code in ('cloud_ai_disabled','invalid_https_base_url','pending_ai_credentials')
                with self.app.db:self.app.db.execute('UPDATE ai_calls SET state="failed",error_code=?,reserved_cost=CASE WHEN ? THEN NULL ELSE reserved_cost END WHERE id=?',(code,int(not_sent or limited),cid))
                if limited:
                    current_attempts=self.app.db.execute('SELECT COUNT(*) FROM ai_call_admission a JOIN ai_calls c ON c.id=a.call_id WHERE a.cache_key=? AND c.run_id=?',
                        (admission['cache_key'],admission['run_id'])).fetchone()[0] if admission else attempt+1
                    retry_after=error_detail.get('retry_after_seconds',0)
                    limit=3 if admission else self.config['maximum_attempts']
                    can_retry=not hard_quota and current_attempts<limit and attempt+1<attempt_limit and retry_after<=120
                    delay=max(min(10*2**(current_attempts-1),60) if admission else min(2**attempt,4),retry_after) if can_retry else None
                    error_detail.update(attempts_current_run=current_attempts,retry_delay_seconds=delay,
                        retry_stop_reason='hard_quota' if hard_quota else 'retry_after_exceeds_safety_limit' if retry_after>120 else 'attempt_limit' if not can_retry else None)
                    with self.app.db:self.app.db.execute('UPDATE ai_call_details SET error_detail=? WHERE call_id=?',(dump(error_detail),cid))
                    if not can_retry:raise AIUnavailable(code,type(exc).__name__) from None
                    if admission:rate_limit_model=model  # Only the next rate retry is pinned; ordinary fallback remains unchanged.
                    self.sleep(delay)
                    continue
                if error_detail is not None:
                    with self.app.db:self.app.db.execute('UPDATE ai_call_details SET error_detail=? WHERE call_id=?',(dump(error_detail),cid))
                if isinstance(exc,SupplierUpstreamError):
                    if upstream_retries>=2 or attempt+1>=attempt_limit:raise AIUnavailable(code) from None
                    upstream_model=model
                    self.sleep(2**upstream_retries)
                    upstream_retries+=1
                    continue
                retry=isinstance(exc,urllib.error.HTTPError) and 500<=exc.code<600
                retry=retry or (not isinstance(exc,urllib.error.HTTPError) and isinstance(exc,(TimeoutError,urllib.error.URLError)))
                if not retry or attempt+1>=self.config['maximum_attempts']:raise AIUnavailable(code,type(exc).__name__) from None
                self.sleep(min(2**attempt,4))
        raise AIUnavailable('attempts_exhausted')


def usage_totals(app,now,period):
    local=now.astimezone(SHANGHAI);start=local.replace(hour=0,minute=0,second=0,microsecond=0)
    if period=='week':start-=timedelta(days=local.weekday())
    start=start.astimezone(timezone.utc)
    r=app.db.execute('SELECT COALESCE(SUM(COALESCE(total_tokens,input_tokens+output_tokens,reserved_tokens)),0),COALESCE(SUM(COALESCE(cost,budget_cost,reserved_cost,0)),0),SUM(CASE WHEN cost IS NULL AND budget_cost IS NULL AND reserved_cost IS NULL THEN 1 ELSE 0 END) FROM ai_calls WHERE at>=? AND environment=?',(iso(start),app.environment)).fetchone()
    return r[0],r[1],r[2] or 0


class MockModelAdapter:
    def __init__(self, app):
        if app.environment!='mock':raise AIUnavailable('mock_ai_forbidden_in_production')
        self.app=app;schema(app)
    def call(self,task,tier,context,now,instruction,images=None,critical=False):
        candidates=context.get('eligible_projects',[])
        if task=='screen':result={'ranked_ids':[x['id'] for x in candidates],'reason':'MOCK stable fixture ranking'}
        elif task=='editor':
            selected=candidates[0] if candidates else None
            result={'selected_project':selected['id'] if selected else None,'candidates':[{'project_id':x['id'],'reason':'MOCK fixture'} for x in candidates],
                    'rejected':[],'reason':'MOCK testing only','risks':[],'confidence':.8,
                    'platforms':selected['templates'] if selected else {},'visual_analysis':'MOCK ONLY: metadata and deterministic ordering; no real visual model judgement'}
        elif task=='review':result={'approved':True,'issues':[],'reason':'MOCK independent review','confidence':.8}
        else:result={'recommendations':[],'risks':['MOCK only'],'reason':'No real strategy evidence','confidence':.5}
        return result,[]
