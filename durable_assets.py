"""Private long-term originals for qualified public projects.

Business metadata remains in content-os-data. Qualified original bytes are
stored as immutable assets on one private GitHub release; Actions artifacts
remain a disposable recovery cache. No credential or signed URL is serialized.
"""
import hashlib,json,os,subprocess
from pathlib import Path
from content_os import dump,utcnow

TAG='content-os-assets-v1'
STORE='private_github_release_v1'


class GitHubReleaseStore:
    def __init__(self,repo=None):
        self.repo=repo or os.environ['GITHUB_REPOSITORY'];self._assets=None
    def _run(self,args,binary=False):
        p=subprocess.run(args,capture_output=True,text=not binary,timeout=120)
        if p.returncode:raise RuntimeError('durable_asset_store_unavailable')
        return p.stdout
    def release(self):
        p=subprocess.run(['gh','api',f'repos/{self.repo}/releases/tags/{TAG}'],capture_output=True,text=True,timeout=30)
        if p.returncode:
            self._run(['gh','release','create',TAG,'--repo',self.repo,'--target','main','--title','Content OS private asset store v1','--notes','Qualified original media only. Private repository; managed by Content OS.'])
            p=subprocess.run(['gh','api',f'repos/{self.repo}/releases/tags/{TAG}'],capture_output=True,text=True,timeout=30)
        if p.returncode:raise RuntimeError('durable_asset_store_unavailable')
        return json.loads(p.stdout)
    def assets(self):
        if self._assets is None:
            release=self.release()
            self._assets={};page=1
            while True:
                assets=json.loads(self._run(['gh','api',f'repos/{self.repo}/releases/{release["id"]}/assets?per_page=100&page={page}']))
                self._assets.update({a['name']:a for a in assets})
                if len(assets)<100:break
                page+=1
        return self._assets
    def put(self,path,name):
        path=Path(path)
        if name not in self.assets():
            if path.name!=name:raise RuntimeError('durable_asset_name_mismatch')
            self._run(['gh','release','upload',TAG,str(path),'--repo',self.repo])
            self._assets=None
        asset=self.assets().get(name)
        if not asset or asset.get('size')!=path.stat().st_size:raise RuntimeError('durable_asset_verification_failed')
        return {'name':name,'asset_id':asset['id'],'size':asset['size']}
    def get(self,name,target):
        asset=self.assets().get(name)
        if not asset:raise RuntimeError('durable_asset_missing')
        raw=self._run(['gh','api',f'repos/{self.repo}/releases/assets/{asset["id"]}','-H','Accept: application/octet-stream'],binary=True)
        Path(target).parent.mkdir(parents=True,exist_ok=True);Path(target).write_bytes(raw)


def _accepted(app,project_id):
    from image_policy import assess
    rows=[a for a in app.rows('assets') if a['project_id']==project_id and (app.root/a['data'].get('path','')).is_file()]
    result=assess(app,rows,project_id)
    return set(result['accepted_ids']) if result['effective_count']>=9 else set()


def sync_qualified(app,store=None,project_ids=None):
    store=store or GitHubReleaseStore();wanted=set(project_ids or [p['id'] for p in app.rows('projects') if p['data'].get('public_collection')])
    accepted={pid:_accepted(app,pid) for pid in wanted};accepted={pid:ids for pid,ids in accepted.items() if ids};uploaded=0
    with app.db:
        for row in app.rows('assets'):
            if row['id'] not in accepted.get(row['project_id'],set()):continue
            data=row['data'];path=app.root/data['path']
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=data.get('sha256'):raise RuntimeError('qualified_asset_bytes_invalid')
            name=data['sha256']+path.suffix.lower();stored=store.put(path,name)
            if data.get('durable_store')!=STORE or data.get('durable_asset_name')!=name:
                data.update(durable_store=STORE,durable_asset_name=name,durable_asset_id=stored['asset_id'],durable_verified_at=utcnow())
                app.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(data),row['id']));uploaded+=1
        if uploaded:app.event('qualified_assets_persisted',{'projects':len(accepted),'assets':uploaded,'store':STORE})
    return {'qualified_projects':len(accepted),'assets_marked':uploaded,'store':STORE}


def restore_missing(app,store=None,asset_ids=None):
    if asset_ids is not None and not asset_ids:return 0
    pending=[]
    for row in app.rows('assets'):
        if asset_ids is not None and row['id'] not in asset_ids:continue
        data=row['data'];path=app.root/data.get('path','')
        if path.is_file() or data.get('durable_store')!=STORE:continue
        pending.append((data,path))
    if not pending:return 0
    store=store or GitHubReleaseStore();restored=0
    for data,path in pending:
        store.get(data['durable_asset_name'],path)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=data.get('sha256'):
            path.unlink(missing_ok=True);raise RuntimeError('durable_asset_checksum_mismatch')
        restored+=1
    return restored
