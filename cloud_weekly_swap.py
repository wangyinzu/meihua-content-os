"""Apply one authenticated weekly primary/backup swap without AI calls."""
import argparse,json,re
from pathlib import Path
from cloud_v1 import restore
from live_ai_dry_run import PreparationRuntime
from persistence import GitHubBranchStore,export_state
from weekly_automation import schema,swap

def execute(root,request_id,plan_id,day):
    if not re.fullmatch(r'[-a-zA-Z0-9]{16,80}',request_id):raise ValueError('invalid_request_id')
    restore(root,Path('cloud-seed.zip'));app=PreparationRuntime(Path(root)/'live_ai')
    try:
        schema(app)
        for row in app.db.execute("SELECT data FROM events WHERE kind='weekly_primary_swapped'"):
            if json.loads(row['data']).get('request_id')==request_id:return {'status':'reused','request_id':request_id}
        swap(app,plan_id,day)
        with app.db:app.event('weekly_primary_swapped',{'request_id':request_id,'plan_id':plan_id,'day':day,'executes_ai':False})
    finally:app.close()
    commit=GitHubBranchStore().save(export_state(root))
    return {'status':'swapped','request_id':request_id,'plan_id':plan_id,'day':day,'durable_commit':commit,'ai_calls':0,'publications':0}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True,type=Path);p.add_argument('--request-id',required=True);p.add_argument('--plan-id',required=True);p.add_argument('--day',required=True);a=p.parse_args()
    print(json.dumps(execute(a.root,a.request_id,a.plan_id,a.day)))
