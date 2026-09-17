"""One-shot safe recovery of already-qualified public originals; no discovery or AI."""
import argparse,json
from pathlib import Path
from cloud_v1 import restore,hydrate
from fixtures import init_mock
from durable_assets import GitHubReleaseStore,restore_missing,sync_qualified
from persistence import GitHubBranchStore,export_state

def run(root):
    restore(root,Path('cloud-seed.zip'));app=init_mock(Path(root)/'public_test',base=root,count=0);store=GitHubReleaseStore()
    try:
        restore_missing(app,store)
        # Legacy qualified rows from the failed short-cache run have verified
        # source hashes but no durable marker yet. Re-fetch exact originals;
        # hydrate rejects changed bytes and observes the existing 60 MB guard.
        hydrate(app)
        result=sync_qualified(app,store)
    finally:app.close()
    payload=export_state(root);commit=GitHubBranchStore().save(payload)
    return result|{'durable_commit':commit,'ai_calls':0,'publications':0}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args();print(json.dumps(run(a.root),ensure_ascii=False))
