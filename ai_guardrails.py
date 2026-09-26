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


class GuardBlocked(RuntimeError):pass


def schema(app):
    app.db.executescript('''
    CREATE TABLE IF NOT EXISTS ai_guard_events(id INTEGER PRIMARY KEY,at TEXT NOT NULL,environment TEXT NOT NULL,task_type TEXT NOT NULL,reason TEXT NOT NULL,context TEXT NOT NULL DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS ai_call_admission(call_id TEXT PRIMARY KEY,cache_key TEXT NOT NULL,content_id TEXT NOT NULL,input_version TEXT NOT NULL,task_type TEXT NOT NULL,trigger_source TEXT NOT NULL,manual_override INTEGER NOT NULL,force_regenerate INTEGER NOT NULL,estimated_input_tokens INTEGER NOT NULL,max_output_tokens INTEGER NOT NULL,max_cost REAL NOT NULL,estimated_cost REAL NOT NULL,upgrade_reason TEXT,result TEXT);
    ''')
    if 'context' not in {r['name'] for r in app.db.execute('PRAGMA table_info(ai_guard_events)')}:
        app.db.execute("ALTER TABLE ai_guard_events ADD COLUMN context TEXT NOT NULL DEFAULT '{}'")


def log_guard_event(app,task,reason,config=None):
    totals=app.db.execute('SELECT COUNT(*),COALESCE(SUM(COALESCE(cost,budget_cost,reserved_cost,0)),0),COALESCE(SUM(cost),0),COALESCE(SUM(budget_cost),0),COALESCE(SUM(reserved_cost),0),SUM(CASE WHEN cost IS NULL THEN 1 ELSE 0 END),SUM(CASE WHEN cost IS NULL AND budget_cost IS NULL AND reserved_cost IS NULL THEN 1 ELSE 0 END) FROM ai_calls WHERE environment=?',(app.environment,)).fetchone()
    calls=totals[0];baseline=getattr(app,'weekly_ai_calls_at_start',calls)
    slot=getattr(app,'weekly_slot_context',{})
    context={'guard_type':'budget' if reason.startswith(('budget_','rate_limit_','remaining_budget_','invalid_dry_run_')) else 'admission',
             'cumulative_cost_or_reservation':totals[1],'known_actual_cost':totals[2],
             'settled_budget_estimate':totals[3],'active_reservations':totals[4],
             'unknown_cost_calls':totals[5] or 0,'unaccounted_cost_calls':totals[6] or 0,
             'budget_limit':(config or {}).get('dry_run_total_cost'),
             'ai_calls_total':calls,'ai_calls_delta':calls-baseline,
             'run_id':os.environ.get('GITHUB_RUN_ID'),'slot':slot}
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
            if config.get('unknown_price_policy')!='user_authorized_token_frequency_supplier_cap' or config.get('supplier_enforced_total_usd')!=5:raise GuardBlocked('pricing_unverified')
            estimated_cost=per_call  # Allocation, never labelled actual/estimated bill.
        else:
            if price.get('currency')!='USD' or not price.get('source'):raise GuardBlocked('pricing_unverified')
            if price.get('all_output_includes_reasoning') is not True or (images and price.get('images_in_input_tokens') is not True):raise GuardBlocked('billing_dimensions_unknown')
            if any(type(price.get(k)) not in (int,float) or not math.isfinite(price[k]) or price[k]<0 for k in ('input','output')):raise GuardBlocked('invalid_price')
            estimated_cost=(estimate*price['input']+output_limit*price['output'])/1e6
        if estimated_cost>per_call:raise GuardBlocked('budget_blocked_per_call')
        content_id=options.get('content_id') or context.get('content_id') or 'account:editorial'
        input_version=options.get('input_version') or digest({'context':context,'instructions':instruction,'images':images})
        cache_key=digest([app.environment,provider,model,task,content_id,input_version,digest({'context':context,'instructions':instruction,'images':images}),config.get('reasoning_effort'),output_limit])
        return {'task_type':task,'content_id':content_id,'input_version':input_version,'cache_key':cache_key,
                'manual_override':manual,'force_regenerate':options.get('force_regenerate',False),'trigger_source':trigger,
                'estimated_input_tokens':estimate,'max_output_tokens':output_limit,'max_cost':per_call,'estimated_cost':estimated_cost,
                'upgrade_reason':options.get('upgrade_reason'),'now':now}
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
    total_cap=config.get('dry_run_total_cost',5)
    authorized_cap=100 if os.environ.get('WEEKLY_PERIOD_BUDGET_100')=='1' else 63 if os.environ.get('SIX_PROJECT_PERIOD_BUDGET_63')=='1' else 25 if os.environ.get("NINE_IMAGE_PERIOD_BUDGET_25")=="1" else 20
    if type(total_cap) not in (int,float) or not math.isfinite(total_cap) or not 0<total_cap<=authorized_cap:
        raise GuardBlocked('invalid_dry_run_total_budget')
    now=p['now'];local=now.astimezone(SHANGHAI)
    starts={'hour':now-timedelta(hours=1),'day':local.replace(hour=0,minute=0,second=0,microsecond=0).astimezone(timezone.utc)}
    starts['week']=starts['day']-timedelta(days=local.weekday())
    for name,key,default in [('hour','MAX_AI_CALLS_PER_HOUR',10),('day','MAX_AI_CALLS_PER_DAY',30)]:
        count=app.db.execute('SELECT COUNT(*) FROM ai_calls WHERE environment=? AND at>=?',(app.environment,starts[name].isoformat())).fetchone()[0]
        if count>=number(key,default,True):raise GuardBlocked('rate_limit_'+name)
    for name in ('day','week'):
        cap=config.get('daily_cost' if name=='day' else 'weekly_cost')
        if type(cap) not in (int,float) or not math.isfinite(cap) or not 0<cap<=total_cap:raise GuardBlocked('remaining_budget_unknown')
        spent=app.db.execute('SELECT SUM(COALESCE(cost,budget_cost,reserved_cost,0)),SUM(CASE WHEN cost IS NULL AND budget_cost IS NULL AND reserved_cost IS NULL THEN 1 ELSE 0 END) FROM ai_calls WHERE environment=? AND at>=?',(app.environment,starts[name].isoformat())).fetchone()
        if spent[1] or (spent[0] or 0)+p['estimated_cost']>cap:raise GuardBlocked('budget_blocked_'+name)
    # This dry-run allocation is cumulative, not reset by day/week boundaries.
    total=app.db.execute('SELECT SUM(COALESCE(cost,budget_cost,reserved_cost,0)),SUM(CASE WHEN cost IS NULL AND budget_cost IS NULL AND reserved_cost IS NULL THEN 1 ELSE 0 END) FROM ai_calls WHERE environment=?',(app.environment,)).fetchone()
    if total[1] or (total[0] or 0)+p['estimated_cost']>total_cap:raise GuardBlocked('budget_blocked_total')


def reserve(app,cid,p):
    app.db.execute('INSERT INTO ai_call_admission(call_id,cache_key,content_id,input_version,task_type,trigger_source,manual_override,force_regenerate,estimated_input_tokens,max_output_tokens,max_cost,estimated_cost,upgrade_reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
       (cid,p['cache_key'],p['content_id'],p['input_version'],p['task_type'],p['trigger_source'],int(p['manual_override']),int(p['force_regenerate']),p['estimated_input_tokens'],p['max_output_tokens'],p['max_cost'],p['estimated_cost'],p['upgrade_reason']))
