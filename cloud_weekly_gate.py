"""Audited, run-owned AI gate toggle for weekly GitHub Actions."""
import argparse,base64,hashlib,json,os,re,subprocess,time,uuid
from datetime import datetime,timezone
from pathlib import Path
from content_os import dump
from persistence import encoded,validate
REPO='wangyinzu/meihua-content-os';BRANCH='control-center-pages'
def api(path,method='GET',body=None):
    args=['gh','api',f'repos/{REPO}/{path}']
    if method!='GET':args+=['--method',method,'--input','-']
    try:p=subprocess.run(args,input=json.dumps(body) if body else None,text=True,capture_output=True,timeout=45)
    except subprocess.TimeoutExpired:raise RuntimeError('weekly_gate_update_failed:network_timeout') from None
    if p.returncode:
        status=re.search(r'HTTP (\d{3})',p.stderr)
        network=re.search(r'(?i)timeout|connection reset|connection refused|network is unreachable|failed to connect|temporary failure|TLS handshake|unexpected EOF|no such host',p.stderr)
        raise RuntimeError('weekly_gate_update_failed'+(':http_'+status[1] if status else ':network_error' if network else ''))
    return json.loads(p.stdout)
def transient(exc):
    reason=str(exc)
    status=re.search(r':http_(\d{3})$',reason)
    return (bool(status and (int(status[1]) in (409,429) or 500<=int(status[1])<600)) or
            reason in ('weekly_gate_update_failed:network_timeout','weekly_gate_update_failed:network_error') or
            isinstance(exc,subprocess.TimeoutExpired))
def read_control():
    for attempt in range(3):
        try:
            item=api(f'contents/control-plane.json?ref={BRANCH}')
            return item,json.loads(base64.b64decode(item['content']))
        except RuntimeError as exc:
            if not transient(exc) or attempt==2:raise
            time.sleep(attempt+1)
def sync_durable_gate(root,enabled,run_id=None):
    for attempt in range(3):
        try:
            _,control=read_control();gate=control.get('weekly_gate') or {}
            if control.get('ai_enabled') is not enabled or (enabled and gate.get('run_id')!=run_id) or (not enabled and gate):
                raise RuntimeError('weekly_gate_owner_changed_before_durable_sync')
            path=Path(root)/'live_ai'/'config.json'
            if path.exists():
                config=json.loads(path.read_text(encoding='utf-8'));config['ai_enabled']=enabled
                path.write_text(dump(config),encoding='utf-8')
            item=api('contents/business-state.json?ref=content-os-data')
            blob=item if item.get('content') else api('git/blobs/'+item['sha'])
            payload=validate(json.loads(base64.b64decode(blob['content'])))
            config=payload['state']['live_ai']['configs']['config.json']
            if enabled and config.get('publishing_disabled') is not True:raise RuntimeError('weekly_gate_refused')
            if config.get('ai_enabled') is enabled:return None
            config['ai_enabled']=enabled
            payload['sha256']=hashlib.sha256(encoded(payload['state'])).hexdigest()
            result=api('contents/business-state.json','PUT',{'branch':'content-os-data','sha':item['sha'],
                'message':f'Sync run-owned AI gate {enabled} ({run_id or "cleanup"})',
                'content':base64.b64encode(encoded(payload)).decode()})
            return result.get('commit',{}).get('sha')
        except (RuntimeError,ValueError,subprocess.TimeoutExpired) as exc:
            if not transient(exc) or attempt==2:raise
            time.sleep(attempt+1)
def _update(action,run_id,root,owner_request_id=None,opening=None):
    changed=False
    for attempt in range(3):
        item,state=read_control()
        pending=state.get('pending_owner_operation') or {}
        owner_request=bool(owner_request_id and pending.get('request_id')==owner_request_id and pending.get('actor') and pending.get('kind') in ('manual_weekly','manual_new_batch','recover_weekly'))
        gate=state.get('weekly_gate')
        if action=='on':
            if state.get('publishing_disabled') is not True or state.get('paused') or (state.get('autonomous_operation') is not True and not owner_request):raise RuntimeError('weekly_gate_refused')
            if gate and gate.get('run_id')==run_id and state.get('ai_enabled') is True:
                if opening is not None:opening[0]=True
                break
            if gate or state.get('ai_enabled') is True:raise RuntimeError('weekly_gate_already_owned')
            gate={'run_id':run_id,'opened_at':datetime.now(timezone.utc).isoformat()};state['weekly_gate']=gate;state['ai_enabled']=True
        elif gate and gate.get('run_id')==run_id:
            state['ai_enabled']=False;state.pop('weekly_gate',None)
        elif not gate and state.get('ai_enabled') is False:break
        else:return {'changed':False,'reason':'not_gate_owner'}
        at=datetime.now(timezone.utc).isoformat();state['changed_at']=at
        state.setdefault('receipts',[]).append({'id':str(uuid.uuid4()),'action':'weekly_ai_'+action,'actor':'github-actions:'+run_id,'at':at,'after':{'paused':state.get('paused',False),'ai_enabled':state['ai_enabled']}})
        payload={'branch':BRANCH,'sha':item['sha'],'message':f'Weekly automation AI gate {action} ({run_id})','content':base64.b64encode(json.dumps(state,separators=(',',':')).encode()).decode()}
        try:
            if action=='on' and opening is not None:opening[0]=True
            api('contents/control-plane.json','PUT',payload)
            changed=True
            break
        except RuntimeError as exc:
            if not transient(exc) or attempt==2:raise
            time.sleep(attempt+1)
    durable_sha=sync_durable_gate(root,state['ai_enabled'],run_id)
    return {'changed':changed,'ai_enabled':state['ai_enabled'],'durable_sha':durable_sha}
def update(action,run_id,root='runtime',owner_request_id=None):
    opening=[False]
    try:return _update(action,run_id,root,owner_request_id,opening)
    except Exception:
        if action=='on' and opening[0]:
            try:_update('off',run_id,root)
            except Exception:raise RuntimeError('weekly_gate_open_incomplete_cleanup_failed') from None
        raise
def cleanup(run_id=None,root='runtime'):
    _,state=read_control();gate=state.get('weekly_gate') or {};owner=gate.get('run_id')
    if not owner:
        if state.get('ai_enabled') is False:
            return {'changed':False,'durable_sha':sync_durable_gate(root,False),'reason':'gate_already_closed'}
        return {'changed':False,'reason':'not_run_owned'}
    if not str(owner).isdigit():raise RuntimeError('invalid_weekly_gate_run_id')
    for attempt in range(3):
        try:run=api('actions/runs/'+str(owner));break
        except RuntimeError as exc:
            if not transient(exc) or attempt==2:raise
            time.sleep(attempt+1)
    if run.get('status')!='completed':return {'changed':False,'reason':'gate_owner_still_active'}
    return update('off',str(owner),root)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['on','off','cleanup']);p.add_argument('--run-id');p.add_argument('--root',default='runtime');p.add_argument('--owner-request-id',default=os.environ.get('MEIHUA_OWNER_REQUEST_ID'));a=p.parse_args()
    if a.action!='cleanup' and not a.run_id:p.error('--run-id is required for on/off')
    print(json.dumps(cleanup(a.run_id,a.root) if a.action=='cleanup' else update(a.action,a.run_id,a.root,a.owner_request_id)))
