"""Read existing private state and reuse Control Center projection, without running business tasks."""
import json,subprocess,tempfile,base64,os
from pathlib import Path
from control_center import projection
REPO='wangyinzu/meihua-content-os'
def gh(path,*args):
 p=subprocess.run(['gh','api',f'repos/{REPO}/{path}',*args],capture_output=True,text=True,timeout=30)
 if p.returncode:raise RuntimeError('snapshot_github_read_failed')
 return json.loads(p.stdout)
def build():
 raw=gh('contents/business-state.json?ref=content-os-data','-H','Accept: application/vnd.github.raw+json')
 with tempfile.TemporaryDirectory() as td:
  root=Path(td);(root/'research').mkdir();(root/'research/control-center-business-state.json').write_text(json.dumps(raw),encoding='utf-8')
  state,_=projection(root)
 state.pop('binding',None);state.pop('runner',None)
 state['origin']['kind']='cloud_live';state['origin']['label']='云端持久化记录';state['origin']['writable']=False
 # Drop private execution payloads; keep presentation fields only.
 allowed='id at model task task_type state error_code input_tokens output_tokens reasoning_tokens reasoning_effort latency_ms reserved_cost actual_cost fallback attempt'.split()
 state['calls']=[{k:c[k] for k in allowed if k in c} for c in state['calls']]
 for p in state['projects']:
  p['facts']=[{k:f[k] for k in ('value','verified','source') if k in f} for f in p['facts']]
  for a in p['assets']:
   for k in ('sha256','origin','source_url'):a.pop(k,None)
 state['history']=[];state['notices']=[]
 tables={t['name']:t['rows'] for t in raw['state']['live_ai']['tables']}
 state['publish_jobs']=[{k:r.get(k) for k in ('id','content_id','platform','state','due_at')} for r in tables.get('publish_jobs',[])]
 state['review_records']=[{'content_id':r['content_id'],'platform':r['platform'],'version':r['version'],'created_at':r['created_at'],'status':json.loads(r['data']).get('status')} for r in tables.get('reviews',[])]
 # Existing private data remains in its original database/branch; this is a derived view.
 return state
if __name__=='__main__':
 out=Path('cockpit-view.json');out.write_text(json.dumps(build(),ensure_ascii=False),encoding='utf-8')
