"""Durable private Actions checkpoints. Missing state never silently resets a run."""
import argparse
import hashlib
import json
import os
import subprocess
import sqlite3
import tempfile
import zipfile
from pathlib import Path


def pack(root,target):
    root=Path(root).resolve();target=Path(target)
    durable=set()
    for dbpath in root.rglob('content.sqlite'):
        db=sqlite3.connect(dbpath);db.row_factory=sqlite3.Row
        try:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assets'").fetchone():
                for row in db.execute('SELECT data FROM assets'):
                    data=json.loads(row['data'])
                    if data.get('durable_store')=='private_github_release_v1':durable.add((dbpath.parent/data['path']).resolve())
        finally:db.close()
    files=[p for p in root.rglob('*') if p.is_file() and p.resolve() not in durable and not set(p.relative_to(root).parts)&{'backups','packages','__pycache__','secrets'} and not p.name.startswith('.env') and p.suffix not in ('.key','.pem')]
    for path in files:
        if path.suffix=='.sqlite':
            db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
            try:
                if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Invalid checkpoint database')
            finally:db.close()
    manifest={p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as z:
        for p in files:z.write(p,p.relative_to(root))
        z.writestr('checkpoint-manifest.json',json.dumps(manifest))
    # This is a short-lived Actions cache, not the per-run network budget and
    # not the durable business-data store. Bound it independently so verified
    # original images can survive between continuation batches.
    limit=min(128,int(os.environ.get('CLOUD_CHECKPOINT_MAX_MB','40')))
    if target.stat().st_size>limit*1024**2:raise ValueError('Checkpoint exceeds zero-cost storage allocation; do not upload')


def unpack(source,target):
    target=Path(target).resolve()
    if target.exists():raise ValueError('Checkpoint target must be new')
    with zipfile.ZipFile(source) as z:
        if sum(p.file_size for p in z.infolist())>250*1024**2:raise ValueError('Checkpoint too large')
        manifest=json.loads(z.read('checkpoint-manifest.json'))
        if set(z.namelist())!=set(manifest)|{'checkpoint-manifest.json'}:raise ValueError('Unexpected checkpoint files')
        for name,sha in manifest.items():
            dest=(target/name).resolve()
            if not dest.is_relative_to(target) or hashlib.sha256(z.read(name)).hexdigest()!=sha:raise ValueError('Checkpoint verification failed')
        target.mkdir(parents=True)
        for name in manifest:
            dest=target/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(z.read(name))


def fetch(target):
    repo=os.environ['GITHUB_REPOSITORY']
    proc=subprocess.run(['gh','api',f'repos/{repo}/actions/artifacts?name=content-state&per_page=20'],capture_output=True,text=True)
    if proc.returncode:raise ValueError('Unable to query private checkpoint inventory')
    artifacts=[a for a in json.loads(proc.stdout)['artifacts'] if not a['expired']]
    if not artifacts:raise ValueError('No checkpoint: initialize manually or restore a backup; automatic reset is forbidden')
    latest=max(artifacts,key=lambda a:(a['created_at'],a['id']))
    with tempfile.TemporaryDirectory() as td:
        proc=subprocess.run(['gh','run','download',str(latest['workflow_run']['id']),'--repo',repo,'--name','content-state','--dir',td],capture_output=True,text=True)
        if proc.returncode:raise ValueError('Unable to download checkpoint')
        unpack(Path(td)/'state.zip',target)


def initialize(source,target):
    repo=os.environ['GITHUB_REPOSITORY']
    proc=subprocess.run(['gh','api',f'repos/{repo}/actions/artifacts?name=content-state&per_page=1'],capture_output=True,text=True)
    if proc.returncode or json.loads(proc.stdout)['total_count']:
        raise ValueError('Existing or unverifiable cloud deployment: refuse to reset state')
    unpack(source,target)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['pack','unpack','fetch','initialize']);p.add_argument('source');p.add_argument('target',nargs='?');a=p.parse_args()
    if a.command=='fetch':fetch(a.source)
    elif a.command=='pack':pack(a.source,a.target)
    elif a.command=='initialize':initialize(a.source,a.target)
    else:unpack(a.source,a.target)
