"""Audited, run-owned AI gate toggle for weekly GitHub Actions."""
import argparse,base64,json,os,re,subprocess,time,uuid
from datetime import datetime,timezone
from pathlib import Path
from content_os import dump
from persistence import GitHubBranchStore,export_state
REPO='wangyinzu/meihua-content-os';BRANCH='control-center-pages'
def api(path,method='GET',body=None):
    args=['gh','api',f'repos/{REPO}/{path}']
    if method!='GET':args+=['--method',method,'--input','-']
    p=subprocess.run(args,input=json.dumps(body) if body else None,text=True,capture_output=True,timeout=45)
    if p.returncode:
        status=re.search(r'HTTP (\d{3})',p.stderr)
        raise RuntimeError('weekly_gate_update_failed'+(':http_'+status[1] if status else ''))
    return json.loads(p.stdout)
def sync_durable_gate(root,enabled):
    path=Path(root)/'live_ai'/'config.json'
    config=json.loads(path.read_text(encoding='utf-8'))
    config['ai_enabled']=enabled
    path.write_text(dump(config),encoding='utf-8')
    return GitHubBranchStore().save(export_state(root))
def update(action,run_id,root='runtime',owner_request_id=None):
    for attempt in range(3):
        item=api(f'contents/control-plane.json?ref={BRANCH}');state=json.loads(base64.b64decode(item['content']))
        pending=state.get('pending_owner_operation') or {}
        owner_request=bool(owner_request_id and pending.get('request_id')==owner_request_id and pending.get('actor') and pending.get('kind') in ('manual_weekly','manual_new_batch','recover_weekly'))
        gate=state.get('weekly_gate')
        if action=='on':
            if state.get('publishing_disabled') is not True or state.get('paused') or (state.get('autonomous_operation') is not True and not owner_request):raise RuntimeError('weekly_gate_refused')
            if gate or state.get('ai_enabled') is True:raise RuntimeError('weekly_gate_already_owned')
            gate={'run_id':run_id,'opened_at':datetime.now(timezone.utc).isoformat()};state['weekly_gate']=gate;state['ai_enabled']=True
        elif gate and gate.get('run_id')==run_id:
            state['ai_enabled']=False;state.pop('weekly_gate',None)
        else:return {'changed':False,'reason':'not_gate_owner'}
        at=datetime.now(timezone.utc).isoformat();state['changed_at']=at
        state.setdefault('receipts',[]).append({'id':str(uuid.uuid4()),'action':'weekly_ai_'+action,'actor':'github-actions:'+run_id,'at':at,'after':{'paused':state.get('paused',False),'ai_enabled':state['ai_enabled']}})
        payload={'branch':BRANCH,'sha':item['sha'],'message':f'Weekly automation AI gate {action} ({run_id})','content':base64.b64encode(json.dumps(state,separators=(',',':')).encode()).decode()}
        try:
            api('contents/control-plane.json','PUT',payload)
            break
        except RuntimeError as exc:
            if str(exc)!='weekly_gate_update_failed:http_409' or attempt==2:raise
            time.sleep(attempt+1)
    durable_sha=sync_durable_gate(root,state['ai_enabled'])
    return {'changed':True,'ai_enabled':state['ai_enabled'],'durable_sha':durable_sha}
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['on','off']);p.add_argument('--run-id',required=True);p.add_argument('--root',default='runtime');p.add_argument('--owner-request-id',default=os.environ.get('MEIHUA_OWNER_REQUEST_ID'));a=p.parse_args();print(json.dumps(update(a.action,a.run_id,a.root,a.owner_request_id)))
