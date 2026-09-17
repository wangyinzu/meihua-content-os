"""One-shot safe recovery of already-qualified public originals; no discovery or AI."""
import argparse,json
from pathlib import Path
from cloud_v1 import restore
from fixtures import init_mock
from durable_assets import GitHubReleaseStore,restore_missing,sync_qualified
from persistence import GitHubBranchStore,export_state
from public_assets import PublicClient,DEFAULT,ingest,_discard_project_assets

def run(root):
    restore(root,Path('cloud-seed.zip'));app=init_mock(Path(root)/'public_test',base=root,count=0);store=GitHubReleaseStore()
    try:
        restore_missing(app,store)
        # Persist every still-complete qualified project first.
        first=sync_qualified(app,store)
        # A failed short-cache upload can leave a qualified legacy row whose
        # original bytes no longer exist. Revisit only that recorded project
        # URL, under the unchanged 12 MB/image and 60 MB/batch limits. This is
        # recovery of the same project, not Discovery of a new candidate.
        report_path=app.root/'public_collection_report.json';recover_ids=set()
        if report_path.exists():
            report=json.loads(report_path.read_text(encoding='utf-8'))
            recover_ids={r.get('project_id') for r in report.get('results',[]) if r.get('image_check',{}).get('effective_count',0)>=9}
        recovered=[]
        client=PublicClient(60*1024**2)
        for project in list(app.rows('projects')):
            data=project['data'];assets=[a for a in app.rows('assets') if a['project_id']==project['id']]
            if project['id'] not in recover_ids or not data.get('public_collection') or not assets or all((app.root/a['data'].get('path','')).is_file() or a['data'].get('durable_store') for a in assets):continue
            source=data.get('source');_discard_project_assets(app,project['id'])
            outcome=ingest(app,client,source,DEFAULT|{'replenish':True,'images_per_project':16,'pages_per_source':4})
            recovered.append({'project_id':project['id'],'source':source,'status':outcome.get('status')})
        second=sync_qualified(app,store)
        result={'qualified_projects':max(first['qualified_projects'],second['qualified_projects']),'assets_marked':first['assets_marked']+second['assets_marked'],'store':first['store'],'recovered_projects':recovered}
    finally:app.close()
    payload=export_state(root);commit=GitHubBranchStore().save(payload)
    return result|{'durable_commit':commit,'ai_calls':0,'publications':0}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args();print(json.dumps(run(a.root),ensure_ascii=False))
