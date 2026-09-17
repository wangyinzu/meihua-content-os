"""Cloud V1 entry: stable production preparation plus isolated public-source test."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from datetime import datetime,timezone
from cloud_once import cycle
from cloud_checkpoint import fetch,unpack
from persistence import GitHubBranchStore,export_state,restore_state
from fixtures import init_mock
from pipeline import Runtime
from public_assets import collect,PublicClient,canonical
from architecture_source_registry import active_source_urls
from ai_decision import run
from learning import context as memory_context,review_all


def restore(root,seed):
    store=GitHubBranchStore();payload=store.load()
    if payload is None:
        # One-time migration of existing deployed state, not a reset/bootstrap.
        fetch(root)
        return 'migrate_existing_checkpoint'
    try:fetch(root)
    except ValueError:
        if Path(root).exists():raise
        unpack(seed,root)  # Static resources only; business DB replaced below.
    restore_state(payload,root)
    import shutil
    for rel in ('ai_test','public_test'):
        child=Path(root)/rel
        if not child.exists():continue
        for name in ('rules','media'):
            shutil.copytree(Path(root)/name,child/name,dirs_exist_ok=True)
        if not (child/'seed.json').exists():shutil.copyfile(Path(root)/'seed.json',child/'seed.json')
    return 'durable_branch'


def hydrate(app, asset_ids=None):
    """Re-download only missing public bytes with original hash. Otherwise block."""
    client=PublicClient()
    for a in app.rows('assets'):
        if asset_ids is not None and a['id'] not in asset_ids:continue
        d=a['data'];path=(app.root/d['path']).resolve()
        if canonical(d.get('source_page','')) in (app.setting('source_restrictions') or {}):continue
        if not path.is_relative_to((app.root/'media').resolve()):raise ValueError('asset_path_escape')
        if path.exists() or d.get('origin')!='public_web':continue
        _,_,raw=client.get(d['source_url'],12_000_000)
        if hashlib.sha256(raw).hexdigest()!=d['sha256']:raise ValueError('source_bytes_changed_requires_new_revision')
        path.parent.mkdir(exist_ok=True,parents=True);path.write_bytes(raw)


def public_cycle(root):
    from cloud_control_gate import admit
    admit()
    child=init_mock(Path(root)/'public_test',base=root,count=0)
    try:
        from image_policy import migrate,assess
        changed=migrate(child)
        child.config.update(ai_enabled=True,publishing_disabled=True,autonomy='human_approval',public_source_test_mode=True,
                            public_collection={'enabled':True,'sources':active_source_urls()+['https://jumaarchitects.be/en/projects','https://www.archdaily.com','https://www.dezeen.com/architecture/','https://www.designboom.com/architecture/','https://architizer.com/projects/','https://divisare.com/villas','https://divisare.com/single-family-houses','https://archinect.com/home/projects','https://worldarchitecture.org/','https://www.e-architect.com/projects','https://www.metalocus.es/en'],
                                               'pages_per_source':4,'projects_per_run':1,'images_per_project':16})
        child.config_path.write_text(json.dumps(child.config),encoding='utf-8')
        # Mock visual context may cover the whole candidate pool; real-AI limits unchanged.
        (child.root/'ai_config.json').write_text(json.dumps({'max_images':16}),encoding='utf-8')
        child.pause(False)
        collection=collect(child,force=changed)
        cid=child.generate('villa-dr')
        villa_reviews={p:child.review(cid,p) for p in ('douyin','xiaohongshu')}
        assert all(any(b['code']=='image_count' for b in r['hard_blocks']) for r in villa_reviews.values())
        results=[run(child,task=t) for t in ('daily','weekly','monthly')]
        child.plan()
        from ai_decision import context
        eligible=context(child)['eligible_projects']
        selected=eligible[0]['id'] if eligible else None
        assets=[a for a in child.rows('assets') if a['project_id']==selected]
        reviews={p:child.review(child.generate(selected),p) for p in ('douyin','xiaohongshu')} if selected else villa_reviews
        if selected:
            assert all(r['image_check']['effective_count']>=9 for r in reviews.values())
        assert child.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0]==0
        review_all(child)
        report={'environment':'mock','collection':collection,'images':len(assets),'pixels':[a['data']['pixels'] for a in assets],
                'tasks':results,'reviews':{p:r['status'] for p,r in reviews.items()},'queue_days':child.db.execute('SELECT COUNT(*) FROM queue').fetchone()[0],
                'selected_project':selected,'villa_dr_reviews':villa_reviews,'real_publication_allowed':False,'learning':memory_context(child)['evidence_status']}
        (Path(root)/'cloud_public_validation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        return report
    finally:child.close()


def validate(root):
    counts={}
    for ns,rel in [('production','.'),('mock','ai_test'),('public_mock','public_test')]:
        app=Runtime(Path(root)/rel)
        try:
            expected='production' if ns=='production' else 'mock'
            assert app.environment==expected
            assert app.db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
            for table in ('content_memory','strategy_memory','experiments','semantic_index'):
                assert not app.db.execute('SELECT 1 FROM '+table+' WHERE environment<>?',(expected,)).fetchone()
            counts[ns]={t:app.db.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in ('queue','events','content_memory','strategy_memory','experiments')}
            if ns=='production':
                assert counts[ns]['content_memory']==0
                assert counts[ns]['strategy_memory']==0
                assert app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0]==0
        finally:app.close()
    # Prove restore without Actions artifacts or original DBs; no network required.
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        payload=export_state(root);restore_state(payload,td)
        assert export_state(td)['sha256']==payload['sha256']
    return counts


def execute(root):
    fields=('AI_PROVIDER','AI_BASE_URL','AI_API_KEY','MODEL_FAST','MODEL_MAIN','MODEL_REASONING')
    if any(os.environ.get(k) for k in fields):raise ValueError('v1_acceptance_requires_mock_only')
    from image_policy import migrate
    for rel in ('.','ai_test','public_test','live_ai'):
        if (Path(root)/rel/'content.sqlite').exists():
            app=Runtime(Path(root)/rel)
            try:migrate(app)
            finally:app.close()
    cycle(root)
    public=public_cycle(root)
    counts=validate(root)
    payload=export_state(root)
    store=GitHubBranchStore();commit=store.save(payload)
    assert store.load()['sha256']==payload['sha256']
    report={'public_chain':public,'counts':counts,'durable_commit':commit,'durable_restore':'passed',
            'mock_isolation':'passed','real_ai_calls':0,'real_publications':0}
    (Path(root)/'v1_cloud_acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    summary=os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary,'a',encoding='utf-8') as out:
            out.write('\n## V1 architecture cloud acceptance\n\nPublic inventory selected candidate: '+str(public.get('selected_project') or 'needs_assets')+'; reviews: '+str(public['reviews'])+'\n\nDurable write/read + restore: PASS. Mock isolation: PASS. Real AI/publishing: OFF.\n\n')
            out.write('Downloaded images: '+str(public['pixels'])+'\n\nData commit: '+commit+'\n')
            out.write('\nDiscovered project links: '+str(public['collection'].get('discovered_projects',0))+'; attempted new candidates: '+str(public['collection'].get('new_candidates_attempted',0))+'\n\nSource stats: '+json.dumps(public['collection'].get('source_stats',{}),ensure_ascii=False)+'\n')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['restore','run']);p.add_argument('--root',type=Path,default=Path('runtime'));a=p.parse_args()
    if a.command=='restore':print(restore(a.root,Path('cloud-seed.zip')))
    else:print(json.dumps(execute(a.root),ensure_ascii=False))
