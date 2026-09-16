"""Migrate minimum image rule, replenish public inventory and invalidate old approval. No AI secrets."""
import json,os,shutil
from pathlib import Path
from datetime import datetime,timezone
from pipeline import Runtime
from live_ai_dry_run import PreparationRuntime
from public_assets import collect,PublicClient,canonical
from image_policy import migrate,assess
from persistence import GitHubBranchStore,export_state
from ai_guardrails import check_budget,GuardBlocked
from content_os import dump
from model_adapter import schema


def execute(root):
    assert not os.environ.get('AI_API_KEY')
    root=Path(root);report={'real_ai_calls':0,'real_publication_allowed':False,'status':'blocked'}
    try:
        for rel in ('.','ai_test','public_test','live_ai'):
            if not (root/rel/'content.sqlite').exists():continue
            app=Runtime(root/rel)
            try:
                migrate(app)
                app.config.update(publishing_disabled=True,autonomy='human_approval')
                app.config_path.write_text(dump(app.config),encoding='utf-8')
            finally:app.close()
        public=Runtime(root/'public_test')
        try:
            public.config.update(public_source_test_mode=True,public_collection={'enabled':True,'sources':['https://jumaarchitects.be/en/projects'],'pages_per_source':4,'projects_per_run':1,'images_per_project':16})
            public.config_path.write_text(dump(public.config),encoding='utf-8')
            report['collection']=collect(public,force=True)
            notes=json.loads(Path('nine_image_visual_notes.json').read_text(encoding='utf-8'))
            with public.db:
                for a in public.rows('assets'):
                    if canonical(a['data'].get('source_page',''))!=notes['project_source']:continue
                    for note in notes['exclusions']:
                        if a['data']['sha256'].startswith(note['sha256_prefix']):
                            a['data']['editorial_exclusion']={'reason':note['reason'],'reviewer':notes['reviewer'],'sha256':a['data']['sha256']}
                            public.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(a['data']),a['id']))
            pools={p['id']:assess(public,[a for a in public.rows('assets') if a['project_id']==p['id']],p['id']) for p in public.rows('projects')}
            candidates=[p for p,check in pools.items() if check['effective_count']>=9]
            report['pools']=pools;report['next_candidate']=candidates[0] if candidates else None
            live=PreparationRuntime(root/'live_ai')
            try:
                schema(live)
                calls_before=live.db.execute("SELECT COUNT(*) FROM ai_calls").fetchone()[0]
                # Real downloaded public bytes are not Mock decisions. Transfer only source inventory.
                for project in public.rows('projects'):
                    if project['id']!='villa-dr' and project['id'] not in candidates:continue
                    pid=project['id']
                    if pid!='villa-dr':
                        data=dict(project['data'],test_only=False,ai_processing_allowed=True,template=None)
                        data['candidate_status']='pending_real_ai_review'
                        with live.db:live.db.execute('INSERT OR IGNORE INTO projects VALUES(?,?)',(pid,dump(data)))
                        for fact in public.rows('facts'):
                            if fact['project_id']==pid:
                                with live.db:live.db.execute('INSERT OR IGNORE INTO facts VALUES(?,?,?)',(fact['id'],pid,dump(fact['data'])))
                    for asset in public.rows('assets'):
                        if asset['project_id']!=pid:continue
                        if asset['data'].get('origin')!='public_web' and pid!='villa-dr':continue
                        if not asset['data'].get('source_url','').startswith('https://jumaarchitects.be/'):continue
                        source=public.root/asset['data']['path']
                        if not source.exists():continue
                        target=live.root/asset['data']['path'];target.parent.mkdir(parents=True,exist_ok=True)
                        shutil.copyfile(source,target)
                        data=dict(asset['data'],ai_processing_allowed=True)
                        with live.db:live.db.execute('INSERT OR IGNORE INTO assets VALUES(?,?,?)',(asset['id'],pid,dump(data)))
                report['villa_dr_reviews']={p:live.review('MH-VILLA-DR',p) for p in ('douyin','xiaohongshu')}
                assert all(r['status']=='blocked' and any(b['code']=='image_count' for b in r['hard_blocks']) for r in report['villa_dr_reviews'].values())
                report['live_villa_inventory']=assess(live,[a for a in live.rows('assets') if a['project_id']=='villa-dr'],'villa-dr')
                config=json.loads((live.root/'ai_config.json').read_text(encoding='utf-8'))
                try:check_budget(live,{'now':datetime.now(timezone.utc),'estimated_cost':1.5},config)
                except GuardBlocked as e:report['real_ai_blocker']=str(e)
                else:report['real_ai_blocker']='requires_changed_asset_incremental_ai_review'
                report['preserved_ai_calls']=live.db.execute('SELECT COUNT(*) FROM ai_calls').fetchone()[0]
                assert report['preserved_ai_calls']==calls_before
                assert live.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0]==0
                with live.db:
                    live.db.execute('UPDATE queue SET content_id=NULL,reason=? WHERE content_id=?',('9-image rule: Villa DR insufficient; next candidate pending fresh AI review','MH-VILLA-DR'))
                    live.event('nine_image_inventory_and_review',report)
            finally:live.close()
            public.plan()
            if candidates:
                # Simulate only the new eligible candidate, with no real provider/key.
                (public.root/'ai_config.json').write_text(json.dumps({'max_images':16}),encoding='utf-8')
                from ai_decision import run
                result=run(public,resume_scope="nine-image-rule")
                report['mock_simulation']=result
                if result['state']=='already_attempted':
                    report['mock_simulation']={'state':'previous_daily_run_preserved','note':'new candidate review exercised below, no real AI call'}
                report['candidate_reviews']={pl:public.review(public.generate(candidates[0]),pl) for pl in ('douyin','xiaohongshu')}
        finally:public.close()
    finally:
        payload=export_state(root);store=GitHubBranchStore();report['durable_commit']=store.save(payload)
        assert store.load()['sha256']==payload['sha256']
        report['durable_readback']='passed'
        (root/'nine_image_acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False,indent=2))
    return report

if __name__=='__main__':execute(Path('runtime'))
