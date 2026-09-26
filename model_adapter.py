"""Responses API transport, durable usage reservations and bounded model failover."""
import json
import math
import os
import ssl
import time
import uuid
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from datetime import timedelta
from content_os import dump, digest
from pipeline import iso
from upstream_errors import SupplierUpstreamError, is_upstream_failure, classify_id_mismatch


class AIUnavailable(RuntimeError): pass
class AIBudgetExceeded(AIUnavailable): pass


def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS ai_calls(id TEXT PRIMARY KEY,at TEXT NOT NULL,environment TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,task TEXT NOT NULL,input_hash TEXT NOT NULL,state TEXT NOT NULL,input_tokens INTEGER,output_tokens INTEGER,cost REAL,reserved_tokens INTEGER NOT NULL,reserved_cost REAL,error_code TEXT,budget_cost REAL);
    CREATE TABLE IF NOT EXISTS ai_decisions(id TEXT PRIMARY KEY,at TEXT NOT NULL,environment TEXT NOT NULL,task TEXT NOT NULL,input_hash TEXT NOT NULL,input_refs TEXT NOT NULL,result TEXT NOT NULL,call_ids TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS ai_runs(key TEXT PRIMARY KEY,at TEXT NOT NULL,state TEXT NOT NULL,decision_id TEXT,error_code TEXT);
    CREATE TABLE IF NOT EXISTS ai_call_details(call_id TEXT PRIMARY KEY,base_url TEXT NOT NULL,reasoning_effort TEXT,reasoning_tokens INTEGER,latency_ms INTEGER,attempt INTEGER NOT NULL,fallback INTEGER NOT NULL,cost_source TEXT,response_id TEXT);
    ''')
    if 'budget_cost' not in {r['name'] for r in app.db.execute('PRAGMA table_info(ai_calls)')}:
        app.db.execute('ALTER TABLE ai_calls ADD COLUMN budget_cost REAL')
    with app.db:
        app.db.execute('''UPDATE ai_calls SET budget_cost=reserved_cost,reserved_cost=NULL
            WHERE cost IS NULL AND reserved_cost IS NOT NULL
              AND (state='completed' OR id IN (SELECT call_id FROM ai_call_details WHERE cost_source IS NOT NULL))''')


def settings(app):
    config = {'daily_tokens': 100000, 'weekly_tokens': 500000, 'daily_cost': None,
              'weekly_cost': None, 'safety_reserve': .25, 'warning_ratio': .8,
              'max_output_tokens': 4000, 'max_input_bytes': 100000,
              'image_token_reserve': 10000, 'timeout_seconds': 45,
              'maximum_attempts': 2, 'prices_per_million': {}, 'max_images': 12}
    path = app.root / 'ai_config.json'
    if path.exists(): config.update(json.loads(path.read_text(encoding='utf-8')))
    if not 1 <= config['maximum_attempts'] <= 3 or not 1 <= config['timeout_seconds'] <= 60:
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
    for name,start in [('day',now.replace(hour=0,minute=0,second=0,microsecond=0)),
                       ('week',(now-timedelta(days=now.weekday())).replace(hour=0,minute=0,second=0,microsecond=0))]:
        rows = [dict(r) for r in app.db.execute('SELECT provider,model,task,COUNT(*) calls,SUM(input_tokens) input_tokens,SUM(output_tokens) output_tokens,SUM(cost) known_cost,SUM(COALESCE(input_tokens+output_tokens,reserved_tokens)) budget_tokens,SUM(COALESCE(cost,budget_cost,reserved_cost,0)) budget_cost,SUM(CASE WHEN cost IS NULL THEN 1 ELSE 0 END) unknown_cost_calls FROM ai_calls WHERE at>=? AND environment=? GROUP BY provider,model,task',(iso(start),app.environment))]
        result[name] = {'groups':rows,'budget_tokens':sum(r['budget_tokens'] or 0 for r in rows),
                        'budget_cost':sum(r['budget_cost'] or 0 for r in rows),
                        'unknown_cost_calls':sum(r['unknown_cost_calls'] for r in rows)}
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): raise AIUnavailable('redirect_rejected')


class ResponsesAdapter:
    def __init__(self, app, transport=None, sleeper=time.sleep):
        self.app=app;self.transport=transport or self._request;self.sleep=sleeper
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
        upstream_retries=0;upstream_model=None
        for attempt in range(max(self.config['maximum_attempts'],3)):
            model=upstream_model or models[min(attempt,len(models)-1)]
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
                for period in ('day','week'):
                    stat=usage_totals(self.app,now,period)
                    token_limit=self.config['daily_tokens' if period=='day' else 'weekly_tokens']
                    cost_limit=self.config['daily_cost' if period=='day' else 'weekly_cost']
                    fraction=1 if critical or admission else 1-self.config['safety_reserve']
                    if stat[0]+reserve>token_limit*fraction:raise AIBudgetExceeded('token_budget_exceeded')
                    if cost_limit is not None and (reserve_cost is None or stat[2] or stat[1]+reserve_cost>cost_limit*fraction):
                        raise AIBudgetExceeded('cost_budget_exceeded_or_unknown_price')
                self.app.db.execute('INSERT INTO ai_calls(id,at,environment,provider,model,task,input_hash,state,input_tokens,output_tokens,cost,reserved_tokens,reserved_cost,error_code,budget_cost) VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL,?,?,NULL,NULL)',(cid,iso(now),self.app.environment,provider,model,task,digest(context),'inflight',reserve,reserve_cost))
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
            started=time.monotonic()
            try:
                result=self.transport(model,instruction,context,images)
                elapsed=round((time.monotonic()-started)*1000)
                u=result.get('usage') or {};it=u.get('input_tokens');ot=u.get('output_tokens')
                if type(it) is not int or type(ot) is not int or it<0 or ot<0:it=ot=None
                cost=(it*price['input']+ot*price['output'])/1e6 if price and it is not None else None
                cost_source='configured_rate_estimate' if cost is not None else 'conservative_reservation_ceiling'
                billed=result.get('cost_usd')
                if type(billed) in (int,float) and math.isfinite(billed) and billed>=0:
                    cost=billed;cost_source='provider_reported_usd'
                rt=(u.get('output_tokens_details') or {}).get('reasoning_tokens')
                if type(rt) is not int or rt<0:rt=None
                with self.app.db:self.app.db.execute('UPDATE ai_call_details SET reasoning_tokens=?,latency_ms=?,cost_source=? WHERE call_id=?',(rt,elapsed,cost_source,cid))
                with self.app.db:self.app.db.execute('UPDATE ai_calls SET state="received",input_tokens=?,output_tokens=?,cost=?,budget_cost=CASE WHEN ? IS NULL THEN reserved_cost ELSE NULL END,reserved_cost=NULL WHERE id=?',(it,ot,cost,cost,cid))
                if admission and ((cost is not None and cost>admission['max_cost']) or (it is not None and it>admission['estimated_input_tokens']) or (ot is not None and ot>admission['max_output_tokens'])):raise AIUnavailable('returned_usage_exceeds_guard')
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
                code='upstream_error' if isinstance(exc,SupplierUpstreamError) else (str(exc) if isinstance(exc,AIUnavailable) and str(exc) else (('http_'+str(exc.code)) if isinstance(exc,urllib.error.HTTPError) else ('invalid_model_json' if isinstance(exc,(ValueError,TypeError)) else type(exc).__name__)))
                not_sent=isinstance(exc,AIUnavailable) and code in ('cloud_ai_disabled','invalid_https_base_url','pending_ai_credentials')
                with self.app.db:self.app.db.execute('UPDATE ai_calls SET state="failed",error_code=?,reserved_cost=CASE WHEN ? THEN NULL ELSE reserved_cost END WHERE id=?',(code,int(not_sent),cid))
                if isinstance(exc,SupplierUpstreamError):
                    if upstream_retries>=2 or attempt+1>=attempt_limit:raise AIUnavailable(code) from None
                    upstream_model=model
                    self.sleep(2**upstream_retries)
                    upstream_retries+=1
                    continue
                # Never persist server error bodies, request headers or exceptions with secrets.
                retry=isinstance(exc,urllib.error.HTTPError) and (exc.code==429 or 500<=exc.code<600)
                retry=retry or (not isinstance(exc,urllib.error.HTTPError) and isinstance(exc,(TimeoutError,urllib.error.URLError)))
                if not retry or attempt+1>=self.config['maximum_attempts']:raise AIUnavailable(code) from None
                self.sleep(min(2**attempt,4))
        raise AIUnavailable('attempts_exhausted')


def usage_totals(app,now,period):
    start=now.replace(hour=0,minute=0,second=0,microsecond=0)
    if period=='week':start-=timedelta(days=now.weekday())
    r=app.db.execute('SELECT COALESCE(SUM(COALESCE(input_tokens+output_tokens,reserved_tokens)),0),COALESCE(SUM(COALESCE(cost,budget_cost,reserved_cost,0)),0),SUM(CASE WHEN cost IS NULL AND budget_cost IS NULL AND reserved_cost IS NULL THEN 1 ELSE 0 END) FROM ai_calls WHERE at>=? AND environment=?',(iso(start),app.environment)).fetchone()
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
