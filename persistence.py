"""Portable business-state export; filesystem and private GitHub branch adapters.

No media, credentials or workflow artifacts. Git is a bounded transition store,
not an unlimited database. Writes are atomic and never force-update a branch.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Protocol

BRANCH='content-os-data'
MAX_BYTES=12*1024**2
ENV_ROOTS={'production':'.','mock':'ai_test','public_mock':'public_test','live_ai':'live_ai'}
CONFIG_FILES=('config.json','ai_config.json','public_collection_checkpoint.json','public_collection_report.json')


class PersistenceAdapter(Protocol):
    def load(self): ...
    def save(self, payload): ...


def encoded(data):return json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()


def validate(payload):
    if payload.get('format')!='meihua-portable-v1':raise ValueError('unknown_persistence_format')
    raw=encoded(payload['state'])
    if len(raw)>MAX_BYTES:raise ValueError('migrate_storage_capacity_limit')
    if hashlib.sha256(raw).hexdigest()!=payload['sha256']:raise ValueError('persistent_state_checksum_mismatch')
    if set(payload['state'])-set(ENV_ROOTS):raise ValueError('invalid_environment_root')
    # No process credential is permitted in any serialized business field.
    text=raw.decode()
    for key,value in os.environ.items():
        if re.search(r'(API_KEY|TOKEN|SECRET|PASSWORD)$',key) and len(value)>=12 and value in text:
            raise ValueError('secret_in_business_state')
    return payload


class FilesystemStore:
    def __init__(self,path):self.path=Path(path)
    def load(self):return validate(json.loads(self.path.read_text(encoding='utf-8'))) if self.path.exists() else None
    def save(self,payload):
        validate(payload);self.path.parent.mkdir(parents=True,exist_ok=True)
        temp=self.path.with_suffix('.pending');temp.write_bytes(encoded(payload));temp.replace(self.path)


class GitHubBranchStore:
    """Official Git data API using runner's ephemeral token; no token is serialized."""
    def __init__(self,repo=None):self.repo=repo or os.environ['GITHUB_REPOSITORY']
    def api(self,path,body=None,missing=False):
        args=['gh','api',f'repos/{self.repo}/{path}']
        if body is not None:args+=['--method','POST','--input','-']
        p=subprocess.run(args,input=json.dumps(body) if body is not None else None,capture_output=True,text=True,timeout=45)
        if p.returncode:
            if missing and 'HTTP 404' in p.stderr:return None
            raise ValueError('durable_store_api_failed')
        return json.loads(p.stdout)
    def ref(self):return self.api('git/ref/heads/'+BRANCH,missing=True)
    def load(self):
        ref=self.ref()
        if ref is None:return None
        commit=self.api('git/commits/'+ref['object']['sha'])
        tree=self.api('git/trees/'+commit['tree']['sha'])
        node=next((x for x in tree['tree'] if x['path']=='business-state.json'),None)
        if not node:raise ValueError('durable_branch_missing_state')
        blob=self.api('git/blobs/'+node['sha'])
        return validate(json.loads(base64.b64decode(blob['content'])))
    def save(self,payload):
        validate(payload)
        previous=self.ref()
        blob=self.api('git/blobs',{'content':base64.b64encode(encoded(payload)).decode(),'encoding':'base64'})
        tree=self.api('git/trees',{'tree':[{'path':'business-state.json','mode':'100644','type':'blob','sha':blob['sha']}]})
        body={'message':'Content OS business-state checkpoint (isolated environments)', 'tree':tree['sha'],'parents':[previous['object']['sha']] if previous else []}
        commit=self.api('git/commits',body)
        # Compare before writing. Repository workflow is additionally serialized.
        current=self.ref()
        if (current or {}).get('object',{}).get('sha')!=(previous or {}).get('object',{}).get('sha'):raise ValueError('durable_state_concurrent_update')
        if previous:
            args=['gh','api',f'repos/{self.repo}/git/refs/heads/{BRANCH}','--method','PATCH','--input','-']
            p=subprocess.run(args,input=json.dumps({'sha':commit['sha'],'force':False}),text=True,capture_output=True,timeout=45)
            if p.returncode:raise ValueError('durable_state_commit_failed')
        else:self.api('git/refs',{'ref':'refs/heads/'+BRANCH,'sha':commit['sha']})
        if self.ref()['object']['sha']!=commit['sha']:raise ValueError('durable_state_verification_failed')
        return commit['sha']


def export_state(root):
    state={};root=Path(root)
    for namespace,rel in ENV_ROOTS.items():
        base=root/rel;path=base/'content.sqlite'
        if not path.exists():continue
        db=sqlite3.connect(path);db.row_factory=sqlite3.Row
        try:
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('invalid_database')
            row=db.execute('SELECT value FROM settings WHERE key="environment"').fetchone()
            env=json.loads(row[0]) if row else 'production'
            if env!=('production' if namespace in ('production','live_ai') else 'mock'):raise ValueError('environment_mismatch')
            tables=[]
            for r in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
                if not re.fullmatch('[a-z_]+',r['name']):raise ValueError('invalid_table_name')
                rows=[dict(x) for x in db.execute('SELECT * FROM "'+r['name']+'"')]
                tables.append({'name':r['name'],'schema':r['sql'],'rows':rows})
            configs={name:json.loads((base/name).read_text(encoding='utf-8')) for name in CONFIG_FILES if (base/name).exists()}
            for config in configs.values():
                if any(re.search(r'(secret|password|api_key|access_token|refresh_token)',k,re.I) and v for k,v in config.items()):raise ValueError('secret_config_forbidden')
            indexes=[r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL ORDER BY name")]
            state[namespace]={'environment':env,'tables':tables,'indexes':indexes,'configs':configs}
        finally:db.close()
    raw=encoded(state)
    return validate({'format':'meihua-portable-v1','state':state,'sha256':hashlib.sha256(raw).hexdigest()})


def restore_state(payload,root):
    validate(payload);root=Path(root)
    for namespace,data in payload['state'].items():
        env='production' if namespace in ('production','live_ai') else 'mock'
        if data['environment']!=env:raise ValueError('environment_mismatch')
        base=root/ENV_ROOTS[namespace];base.mkdir(parents=True,exist_ok=True)
        dest=base/'content.sqlite'
        if dest.exists():
            existing=sqlite3.connect(dest)
            try:
                actual=existing.execute('SELECT value FROM settings WHERE key="environment"').fetchone()
                if actual and json.loads(actual[0])!=env:raise ValueError('refuse_cross_environment_restore')
            finally:existing.close()
        temp=base/'restore.pending.sqlite'
        if temp.exists():raise ValueError('previous_restore_incomplete')
        db=sqlite3.connect(temp)
        try:
            for table in data['tables']:
                name=table['name']
                if not re.fullmatch('[a-z_]+',name) or not re.match(r'CREATE TABLE (?:IF NOT EXISTS )?["\[]?'+re.escape(name)+r'["\]]?\s*\(',table['schema'],re.I):raise ValueError('invalid_restore_schema')
                db.execute(table['schema'])
                for row in table['rows']:
                    if any(not re.fullmatch('[a-z_]+',k) for k in row):raise ValueError('invalid_column')
                    db.execute('INSERT INTO "'+name+'" ('+','.join('"'+k+'"' for k in row)+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
            for statement in data.get('indexes',[]):
                if not re.match(r'CREATE (?:UNIQUE )?INDEX ',statement,re.I):raise ValueError('invalid_index_schema')
                db.execute(statement)
            row=db.execute('SELECT value FROM settings WHERE key="environment"').fetchone()
            actual=json.loads(row[0]) if row else 'production'
            if actual!=env:raise ValueError('restored_environment_mismatch')
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('restore_integrity_failed')
            db.commit()
        finally:db.close()
        temp.replace(dest)
        for name,config in data['configs'].items():
            if name not in CONFIG_FILES:raise ValueError('invalid_config_path')
            (base/name).write_bytes(encoded(config))
        # Referenced media can expire independently. Never invent missing bytes.
        (base/'media').mkdir(exist_ok=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['save','restore']);p.add_argument('root',type=Path);a=p.parse_args()
    store=GitHubBranchStore()
    if a.command=='save':print('Durable business-state commit:',store.save(export_state(a.root)))
    else:
        payload=store.load()
        if payload is None:raise ValueError('no_durable_state')
        restore_state(payload,a.root)
