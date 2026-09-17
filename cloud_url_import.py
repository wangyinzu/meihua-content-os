"""Authenticated URL Import runner. Reuses the existing public-asset gates."""
import argparse,json
from pathlib import Path
from urllib.parse import urlsplit
from cloud_v1 import restore
from fixtures import init_mock
from public_assets import PublicClient,DEFAULT,canonical,ingest,public_url
from durable_assets import GitHubReleaseStore,sync_qualified
from persistence import GitHubBranchStore,export_state
from image_policy import assess

def run(root,url,request_id):
    url=public_url(url)
    if urlsplit(url).scheme!='https:':raise ValueError('public_https_only')
    restore(root,Path('cloud-seed.zip'));app=init_mock(Path(root)/'public_test',base=root,count=0);store=GitHubReleaseStore()
    try:
        for event in app.rows('events'):
            if event['kind']=='url_project_imported' and event['data'].get('request_id')==request_id:
                return {'request_id':request_id,'result':{'status':'reused_request'},'ai_calls':0,'publications':0}
        existing=next((p for p in app.rows('projects') if canonical(p['data'].get('source',''))==canonical(url)),None)
        if existing:
            rows=[a for a in app.rows('assets') if a['project_id']==existing['id']]
            check=assess(app,rows,existing['id'])
            if check['effective_count']>=9:
                persisted=sync_qualified(app,store,{existing['id']})
                result={'status':'reused','project_id':existing['id'],'source':canonical(url),'image_check':check,'durable':persisted}
            else:result=None
        else:result=None
        if result is None:
            config=DEFAULT|{'replenish':True,'images_per_project':16,'pages_per_source':4}
            result=ingest(app,PublicClient(60*1024**2),url,config)
            if result.get('project_id'):
                rows=[a for a in app.rows('assets') if a['project_id']==result['project_id']]
                check=assess(app,rows,result['project_id']);result['image_check']=check
                if check['effective_count']>=9:
                    result['candidate_state']='qualified';result['durable']=sync_qualified(app,store,{result['project_id']})
                else:
                    from public_assets import _discard_incomplete_project,_discard_project_assets
                    project=next((p for p in app.rows('projects') if p['id']==result['project_id']),None)
                    if project:
                        try:_discard_incomplete_project(app,result['project_id'])
                        except Exception:_discard_project_assets(app,result['project_id'])
                    result['candidate_state']='rejected_insufficient_images'
            with app.db:app.event('url_project_imported',{'request_id':request_id,'source':canonical(url),'status':result.get('candidate_state',result.get('status')),'project_id':result.get('project_id'),'executes_ai':False})
    finally:app.close()
    commit=GitHubBranchStore().save(export_state(root))
    return {'request_id':request_id,'result':result,'durable_commit':commit,'ai_calls':0,'publications':0}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--url',required=True);p.add_argument('--request-id',required=True);a=p.parse_args()
    if not __import__('re').fullmatch(r'[-a-zA-Z0-9]{16,80}',a.request_id):raise ValueError('invalid_request_id')
    print(json.dumps(run(a.root,a.url,a.request_id),ensure_ascii=False))
