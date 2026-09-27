"""Fail-closed admission control for every production Responses call."""
import json
import math
import os
from datetime import datetime,timedelta,timezone
from content_os import digest,dump,utcnow

SHANGHAI=timezone(timedelta(hours=8),'Asia/Shanghai')
ALLOWED={'topic_generation','topic_ranking','visual_analysis','asset_selection','cover_selection',
         'platform_copy_generation','ai_review','strategy_review','weekly_review','monthly_review'}
ALIASES={'screen':'topic_ranking','editor':'platform_copy_generation','review':'ai_review',
         'daily':'topic_generation','weekly':'weekly_review','monthly':'monthly_review'}
DEFAULTS={'fast':(30000,2000,.50),'main':(80000,6000,1.50),'reasoning':(120000,12000,1.50)}
WEEKLY_SLOT_CALLS={'visual_analysis':2,'editor':1,'review':2}
RETRIES_PER_STAGE=3
WEEKLY_SLOT_COUNT=14
EXPECTED_WEEKLY_RUN_CALLS=67
CALL_HEADROOM=1.25
EMERGENCY_USD_CAP=130


def derive_token_budgets(calls,per_run_calls=None):
    tiers={'visual_analysis':'main','editor':'main','review':'main'};caps={}
    for task,tier in tiers.items():
        observed=max((max(r.get('reserved_tokens') or 0,r.get('total_tokens') or 0,
                          (r.get('input_tokens') or 0)+(r.get('output_tokens') or 0))
                      for r in calls if r.get('task')==task),default=0)
        input_cap,output_cap,_=DEFAULTS[tier]
        derived=math.ceil(observed*1.25) if observed else input_cap+output_cap
        caps[task]=min(input_cap+output_cap,derived)
    per_slot=sum(caps[t]*n for t,n in WEEKLY_SLOT_CALLS.items())*RETRIES_PER_STAGE
    weekly_calls=WEEKLY_SLOT_COUNT*sum(WEEKLY_SLOT_CALLS.values())*RETRIES_PER_STAGE
    if per_run_calls is None:per_run_calls=math.ceil(EXPECTED_WEEKLY_RUN_CALLS*CALL_HEADROOM)
    weekly_tokens=WEEKLY_SLOT_COUNT*per_slot
    return {'per_call_token_caps':caps,'per_slot_tokens':per_slot,
            'per_run_tokens':weekly_tokens,
            'daily_tokens':weekly_tokens,
            'weekly_tokens':weekly_tokens,'per_run_call_limit':per_run_calls,
            'per_hour_call_limit':per_run_calls,'per_day_call_limit':per_run_calls,
            'per_slot_call_limit':sum(WEEKLY_SLOT_CALLS.values())*RETRIES_PER_STAGE,
            'weekly_call_limit':weekly_calls,
            'emergency_usd_cap':EMERGENCY_USD_CAP}


class GuardBlocked(RuntimeError):pass


def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS ai_guard_events(id INTEGER PRIMARY KEY,at TEXT NOT NULL,environment TEXT NOT NULL,task_type TEXT NOT NULL,reason TEXT NOT NULL,context TEXT NOT NULL DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS ai_call_admission(call_id TEXT PRIMARY KEY,cache_key TEXT NOT NULL,content_id TEXT NOT NULL,input_version TEXT NOT NULL,task_type TEXT NOT NULL,trigger_source TEXT NOT NULL,manual_override INTEGER NOT NULL,force_regenerate INTEGER NOT NULL,estimated_input_tokens INTEGER NOT NULL,max_output_tokens INTEGER NOT NULL,max_cost REAL NOT NULL,estimated_cost REAL NOT NULL,upgrade_reason TEXT,result TEXT);
    ''')
    if 'context' not in {r['name'] for r in app.db.execute('PRAGMA table_info(ai_guard_events)')}:
        app.db.execute("ALTER TABLE ai_guard_events ADD COLUMN context TEXT NOT NULL DEFAULT '{}'")


def log_guard_event(app,task,reason,config=None):
    now=datetime.now(timezone.utc);week_start=(now.astimezone(SHANGHAI).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=now.astimezone(SHANGHAI).weekday())).astimezone(timezone.utc).isoformat()
    run_id=getattr(app,'ai_run_id',None) or os.environ.get('GITHUB_RUN_ID');slot=getattr(app,'weekly_slot_context',{})
    totals=app.db.execute('''SELECT COUNT(*),COALESCE(SUM(COALESCE(c.cost,c.budget_cost,c.reserved_cost,0)),0),COALESCE(SUM(CASE WHEN d.cost_source='provider_reported_usd' THEN c.cost ELSE 0 END),0),COALESCE(SUM(c.budget_cost),0)+COALESCE(SUM(CASE WHEN d.cost_source='configured_rate_estimate' THEN c.cost ELSE 0 END),0),COALESCE(SUM(c.reserved_cost),0),SUM(CASE WHEN c.cost IS NULL THEN 1 ELSE 0 END),SUM(CASE WHEN c.cost IS NULL AND c.budget_cost IS NULL AND c.reserved_cost IS NULL THEN 1 ELSE 0 END),COALESCE(SUM(COALESCE(c.total_tokens,c.input_tokens+c.output_tokens,c.reserved_tokens)),0)
        FROM ai_calls c LEFT JOIN ai_call_details d ON d.call_id=c.id WHERE c.environment=? AND c.run_id=?''',(app.environment,run_id)).fetchone() if run_id else (0,0,0,0,0,0,0,0)
    weekly=app.db.execute('SELECT COALESCE(SUM(COALESCE(total_tokens,input_tokens+output_tokens,reserved_tokens)),0) FROM ai_calls WHERE environment=? AND at>=?',(app.environment,week_start)).fetchone()[0]
    baseline=getattr(app,'weekly_ai_calls_at_start',totals[0]);slot_key='|'.join(str(slot.get(k,'')) for k in ('plan_id','day','role')) if slot else None
    slot_tokens=app.db.execute('SELECT COALESCE(SUM(COALESCE(total_tokens,input_tokens+output_tokens,reserved_tokens)),0) FROM ai_calls WHERE environment=? AND slot_key=?',(app.environment,slot_key)).fetchone()[0] if slot_key else 0
    slot=getattr(app,'weekly_slot_context',{})
    context={'guard_type':'budget' if reason.startswith(('budget_','token_budget_','call_limit_','rate_limit_','emergency_usd_cap','invalid_budget:')) else 'admission',
             'cumulative_cost_or_reservation':totals[1],'known_actual_cost':totals[2],
             'settled_budget_estimate':totals[3],'active_reservations':totals[4],
             'unknown_cost_calls':totals[5] or 0,'unaccounted_cost_calls':totals[6] or 0,
             'emergency_usd_cap':(config or {}).get('emergency_usd_cap',EMERGENCY_USD_CAP),
             'run_tokens':totals[7],'run_token_limit':(config or {}).get('per_run_tokens'),
             'run_call_limit':(config or {}).get('per_run_call_limit'),
             'hour_call_limit':(config or {}).get('per_hour_call_limit'),
             'day_call_limit':(config or {}).get('per_day_call_limit'),
             'weekly_tokens':weekly,'weekly_token_limit':(config or {}).get('weekly_tokens'),
             'slot_tokens':slot_tokens,'slot_token_limit':(config or {}).get('per_slot_tokens'),
             'ai_calls_total':totals[0],'ai_calls_delta':totals[0]-baseline,
             'run_id':run_id,'slot':slot}
    with app.db:
        app.db.execute('INSERT INTO ai_guard_events(at,environment,task_type,reason,context) VALUES(?,?,?,?,?)',
                       (utcnow(),app.environment,task,reason,dump(context)))


def number(name,default,integer=False):
    raw=os.environ.get(name,default)
    try:value=int(raw) if integer else float(raw)
    except (ValueError,TypeError):raise GuardBlocked('invalid_limit:'+name)
    if not math.isfinite(value) or value<=0:raise GuardBlocked('invalid_limit:'+name)
    return value


def in_window(now,task,windows):
    if not isinstance(windows,dict) or windows.get('timezone')!='Asia/Shanghai':return False
    key='weekly' if task=='weekly_review' else 'monthly' if task=='monthly_review' else 'daily'
    rules=windows.get(key,[])
    if not isinstance(rules,list):return False
    local=now.astimezone(SHANGHAI);minute=local.hour*60+local.minute
    for r in rules:
        try:
            days=r['weekdays']
            if any(type(d) is not int or d not in range(1,8) for d in days):return False
            a=datetime.strptime(r['start'],'%H:%M');b=datetime.strptime(r['end'],'%H:%M')
            start=a.hour*60+a.minute;end=b.hour*60+b.minute
            # Overnight windows must be explicitly split at midnight.
            if start>=end:return False
            if local.isoweekday() in days and start<=minute<end:return True
        except (KeyError,ValueError,TypeError):return False
    return False


def plan(app,task,tier,provider,model,instruction,context,images,config,options):
    schema(app)
    try:
        if task not in ALLOWED:raise GuardBlocked('task_not_allowlisted')
        if tier not in DEFAULTS:raise GuardBlocked('unknown_model_tier')
        if type(options.get('manual_override',False)) is not bool or type(options.get('force_regenerate',False)) is not bool:raise GuardBlocked('invalid_override_type')
        manual=options.get('manual_override',False);trigger=options.get('trigger_source','scheduler')
        if manual and trigger!='manual':raise GuardBlocked('manual_override_requires_manual_trigger')
        now=datetime.now(timezone.utc)
        try:windows=json.loads(os.environ.get('AI_RUN_WINDOWS','{}'))
        except (ValueError,TypeError):raise GuardBlocked('invalid_run_windows')
        if not manual and not in_window(now,task,windows):raise GuardBlocked('outside_run_window')
        reasoning=model==os.environ.get('MODEL_REASONING') and model not in (os.environ.get('MODEL_FAST'),os.environ.get('MODEL_MAIN'))
        if tier=='reasoning' or reasoning:
            if task not in ('weekly_review','monthly_review','strategy_review','ai_review'):raise GuardBlocked('reasoning_task_not_allowed')
            if task in ('strategy_review','ai_review') and (options.get('complexity') not in ('high','high_risk') or not options.get('upgrade_reason')):raise GuardBlocked('reasoning_requires_complexity_evidence')
        if options.get('upgraded_from') and not options.get('upgrade_reason'):raise GuardBlocked('upgrade_reason_required')
        limits=DEFAULTS[tier]
        input_limit=number('MAX_INPUT_TOKENS_'+tier.upper(),limits[0],True)
        output_limit=number('MAX_OUTPUT_TOKENS_'+tier.upper(),limits[1],True)
        per_call=number('MAX_COST_PER_CALL_'+tier.upper(),limits[2])
        # Conservative verified-tokenizer bound: UTF-8 bytes, not chars/4.
        estimate=len(dump(context).encode())+len(instruction.encode())+512
        for image in images:
            if image.get('type')=='input_image':
                bound=config.get('verified_image_token_upper_bound')
                if type(bound) is not int or bound<=0:raise GuardBlocked('visual_token_bound_unknown')
                estimate+=bound
            elif image.get('type')=='input_text':estimate+=len(image.get('text','').encode())+32
            else:raise GuardBlocked('unrecognized_input_block')
        if estimate>input_limit:raise GuardBlocked('input_token_limit_reduce_context')
        price=config.get('prices_per_million',{}).get(model)
        unknown=not price or price.get('verified') is not True
        if unknown:
            estimated_cost=per_call  # Emergency allocation only; actual USD remains unknown.
        else:
            if price.get('currency')!='USD' or not price.get('source'):raise GuardBlocked('pricing_unverified')
            if price.get('all_output_includes_reasoning') is not True or (images and price.get('images_in_input_tokens') is not True):raise GuardBlocked('billing_dimensions_unknown')
            if any(type(price.get(k)) not in (int,float) or not math.isfinite(price[k]) or price[k]<0 for k in ('input','output')):raise GuardBlocked('invalid_price')
            estimated_cost=(estimate*price['input']+output_limit*price['output'])/1e6
        token_caps=config.get('per_call_token_caps',{})
        token_cap=token_caps.get(task)
        if token_cap is None:
            token_cap=next((token_caps[a] for a,target in ALIASES.items() if target==task and a in token_caps),input_limit+output_limit)
        reserved_tokens=estimate+output_limit
        if type(token_cap) is not int or token_cap<=0 or reserved_tokens>token_cap:raise GuardBlocked('token_budget_per_call')
        content_id=options.get('content_id') or context.get('content_id') or 'account:editorial'
        input_version=options.get('input_version') or digest({'context':context,'instructions':instruction,'images':images})
        cache_key=digest([app.environment,provider,model,task,content_id,input_version,digest({'context':context,'instructions':instruction,'images':images}),config.get('reasoning_effort'),output_limit])
        run_id=getattr(app,'ai_run_id',None) or os.environ.get('GITHUB_RUN_ID') or f'local-{id(app)}'
        slot=getattr(app,'weekly_slot_context',{})
        slot_key='|'.join(str(slot.get(k,'')) for k in ('plan_id','day','role')) if slot else None
        return {'task_type':task,'content_id':content_id,'input_version':input_version,'cache_key':cache_key,
                'manual_override':manual,'force_regenerate':options.get('force_regenerate',False),'trigger_source':trigger,
                'estimated_input_tokens':estimate,'max_output_tokens':output_limit,'max_cost':per_call,'estimated_cost':estimated_cost,
                'per_call_token_limit':token_cap,'estimated_total_tokens':reserved_tokens,
                'run_id':run_id,'slot_key':slot_key,'upgrade_reason':options.get('upgrade_reason'),'now':now}
    except GuardBlocked as exc:
        log_guard_event(app,task,str(exc),config)
        raise


def cached(app,p):
    row=app.db.execute('SELECT c.id,c.state,a.result FROM ai_call_admission a JOIN ai_calls c ON c.id=a.call_id WHERE a.cache_key=? ORDER BY c.at DESC LIMIT 1',(p['cache_key'],)).fetchone()
    if not row:return None
    if row['state']=='completed' and row['result'] and not p['force_regenerate']:return json.loads(row['result']),[row['id']]
    if row['state']!='completed' and not p['force_regenerate']:
        log_guard_event(app,p['task_type'],'prior_call_failed_or_unknown')
        raise GuardBlocked('prior_call_failed_or_unknown')
    return None


def check_budget(app,p,config):
    config={**{'daily_tokens':100000,'weekly_tokens':500000,'per_run_tokens':config.get('daily_tokens',100000),
               'per_slot_tokens':1000000,'per_run_call_limit':30,'per_slot_call_limit':15,
               'per_hour_call_limit':10,'per_day_call_limit':30,
               'weekly_call_limit':210,'emergency_usd_cap':EMERGENCY_USD_CAP},**config}
    now=p['now'];local=now.astimezone(SHANGHAI);run_id=p.get('run_id') or os.environ.get('GITHUB_RUN_ID') or f'local-{id(app)}'
    for key in ('per_run_tokens','daily_tokens','weekly_tokens','per_slot_tokens','per_run_call_limit','per_hour_call_limit','per_day_call_limit','per_slot_call_limit','weekly_call_limit','emergency_usd_cap'):
        value=config.get(key)
        if type(value) not in (int,float) or not math.isfinite(value) or value<=0:raise GuardBlocked('invalid_budget:'+key)
    starts={'hour':now-timedelta(hours=1),'day':local.replace(hour=0,minute=0,second=0,microsecond=0).astimezone(timezone.utc)}
    starts['week']=(local.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=local.weekday())).astimezone(timezone.utc)
    manual=p.get('manual_override') is True and p.get('trigger_source')=='manual'
    if not manual:
        for name,key,limit in [('hour','MAX_AI_CALLS_PER_HOUR',config['per_hour_call_limit']),('day','MAX_AI_CALLS_PER_DAY',config['per_day_call_limit'])]:
            count=app.db.execute('SELECT COUNT(*) FROM ai_calls WHERE environment=? AND at>=?',(app.environment,starts[name].isoformat())).fetchone()[0]
            if count>=number(key,limit,True):raise GuardBlocked('rate_limit_'+name)
    token_sql='COALESCE(SUM(COALESCE(total_tokens,input_tokens+output_tokens,reserved_tokens)),0)'
    run=app.db.execute(f'SELECT {token_sql},COUNT(*) FROM ai_calls WHERE environment=? AND run_id=?',(app.environment,run_id)).fetchone()
    weekly=app.db.execute(f'SELECT {token_sql},COUNT(*) FROM ai_calls WHERE environment=? AND at>=?',(app.environment,starts['week'].isoformat())).fetchone()
    daily=app.db.execute(f'SELECT {token_sql} FROM ai_calls WHERE environment=? AND at>=?',(app.environment,starts['day'].isoformat())).fetchone()[0]
    run_calls=number('MAX_AI_CALLS_PER_RUN',config.get('per_run_call_limit',30),True)
    if run[1]>=run_calls:raise GuardBlocked('call_limit_run')
    if not manual and weekly[1]>=config.get('weekly_call_limit',210):raise GuardBlocked('call_limit_week')
    reservation=p.get('estimated_total_tokens',p.get('estimated_input_tokens',0)+p.get('max_output_tokens',0))
    if run[0]+reservation>config.get('per_run_tokens',config.get('daily_tokens',100000)):raise GuardBlocked('token_budget_run')
    if not manual and daily+reservation>config.get('daily_tokens',100000):raise GuardBlocked('token_budget_day')
    if not manual and weekly[0]+reservation>config.get('weekly_tokens',500000):raise GuardBlocked('token_budget_week')
    slot_key=p.get('slot_key')
    if slot_key:
        slot=app.db.execute(f'SELECT {token_sql},COUNT(*) FROM ai_calls WHERE environment=? AND slot_key=? AND run_id=?',(app.environment,slot_key,run_id)).fetchone()
        if slot[1]>=config.get('per_slot_call_limit',15):raise GuardBlocked('call_limit_slot')
        if slot[0]+reservation>config.get('per_slot_tokens',1_000_000):raise GuardBlocked('token_budget_slot')
    emergency=config.get('emergency_usd_cap',EMERGENCY_USD_CAP)
    if type(emergency) not in (int,float) or not math.isfinite(emergency) or emergency<=0:raise GuardBlocked('invalid_emergency_usd_cap')
    usd=app.db.execute('SELECT COALESCE(SUM(COALESCE(cost,budget_cost,reserved_cost,0)),0) FROM ai_calls WHERE environment=? AND run_id=?',(app.environment,run_id)).fetchone()[0]
    if usd+p.get('estimated_cost',0)>emergency:raise GuardBlocked('emergency_usd_cap')


def reserve(app,cid,p):
    app.db.execute('INSERT INTO ai_call_admission(call_id,cache_key,content_id,input_version,task_type,trigger_source,manual_override,force_regenerate,estimated_input_tokens,max_output_tokens,max_cost,estimated_cost,upgrade_reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
       (cid,p['cache_key'],p['content_id'],p['input_version'],p['task_type'],p['trigger_source'],int(p['manual_override']),int(p['force_regenerate']),p['estimated_input_tokens'],p['max_output_tokens'],p['max_cost'],p['estimated_cost'],p['upgrade_reason']))
