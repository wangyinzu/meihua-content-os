"""Manual, one-account real-AI preparation. Never creates a publishing job."""
import json
import os
import shutil
from pathlib import Path
from datetime import datetime,timezone
from content_os import dump,utcnow,digest
from pipeline import Runtime
from model_adapter import ResponsesAdapter,schema,usage
from ai_decision import context,run
from persistence import GitHubBranchStore,export_state


def preparation_instruction(task,instruction):
    if task not in ('editor','review'):return instruction
    return instruction+''' This execution is private pre-publication draft preparation only.
The program's PreparationRuntime has already separated preparation gates from publication prerequisites.
Missing standalone publication permission and needs_approval are NOT prohibitions on preparing a private draft;
retain them as publication limitations and never claim authorization. The target is human approval, not publication.
All factual, privacy, duplication, explicit source prohibitions, paid-use restrictions and takedown rules remain binding.
Use only the supplied verified facts and visible eligible assets. Existing template prose is a reference, not a fact:
make all image-count statements match the actual selected asset IDs. Keep attribution and source_url unchanged.
If selected_project is null, platforms must be an empty object, not per-platform null placeholders.
Review draft quality and evidence independently; do not require publication approval before preparing its own draft.'''


def authorized_budget_config(config, total_cap):
    """Only change the cumulative allocation; retain all independent guards."""
    return dict(config, dry_run_total_cost=total_cap)


def apply_verified_review_edits(result, appearance_only=False):
    """Exact editorial edits requested by review cbf529; no model regeneration."""
    substitutions={'浅色石质台面':'浅色台面','浅色石材':'浅色表面',
                   '浅色砖面':'浅色砌筑肌理','工作区域':'窗边桌面区域'}
    if appearance_only:
        substitutions.update({
            '浅色砌筑肌理先收住建筑轮廓':'浅色墙面上的横竖纹理先收住建筑轮廓',
            '浅色砌筑肌理保持了完整的体量感，横向与竖向纹理带来细微变化':'浅色墙面呈现横向与竖向排列的纹理，带来细微变化',
            '浅色砌筑肌理':'浅色横竖纹理',
            '横向与竖向砌筑纹理':'横向与竖向排列的纹理',
            '两侧柔和的透光表面':'两侧发亮的浅色表面',
            '两侧透光表面':'两侧发亮的浅色表面'})
    def edit(value):
        if isinstance(value,str):
            for before,after in substitutions.items():value=value.replace(before,after)
            return value
        if isinstance(value,list):return [edit(x) for x in value]
        if isinstance(value,dict):return {k:edit(v) for k,v in value.items()}
        return value
    revised=edit(result)
    for pl in ('douyin','xiaohongshu'):
        for key in ('asset_ids','cover_asset','fact_ids','source_url','attribution','hashtags','rule_version'):
            assert revised['platforms'][pl][key]==result['platforms'][pl][key]
    return revised


class PreparationRuntime(Runtime):
    def review(self,cid,platform,persist=True,**kwargs):
        r=super().review(cid,platform,False,**kwargs)
        # Preparation approval is NOT publishing approval. Keep every original
        # gate visible; only publication-only prerequisites are deferred here.
        deferred={'integration','history','platform','semantic_review','approval'}
        r['publication_hard_blocks']=r['hard_blocks']
        r['hard_blocks']=[b for b in r['hard_blocks'] if b['code'] not in deferred]
        r['rights_result']=r['rights_status']
        approved=self.db.execute('SELECT 1 FROM approvals WHERE content_id=? AND platform=? AND version=? AND binding=?',(cid,platform,r['version'],r['binding'])).fetchone()
        r['internal_production_status']='complete' if not r['hard_blocks'] else 'blocked'
        r['status']='blocked' if r['hard_blocks'] else 'rights_pending' if r['rights_status']=='rights_pending' else 'production_complete' if approved else 'needs_approval'
        r['publication_allowed']=False
        if persist:
            with self.db:
                self.db.execute('INSERT INTO reviews(content_id,platform,version,data,created_at) VALUES(?,?,?,?,?)',(cid,platform,r['version'],dump(r),utcnow()))
        return r
    def enqueue(self,*a,**k):raise ValueError('real_publishing_forbidden')
    def publish_due(self,*a,**k):raise ValueError('real_publishing_forbidden')


def initialize(root):
    base=Runtime(root);source=Runtime(root/'public_test');target=root/'live_ai'
    try:
        if (target/'content.sqlite').exists():return PreparationRuntime(target)
        target.mkdir(parents=True,exist_ok=True);(target/'media').mkdir(exist_ok=True)
        seed=json.loads((root/'seed.json').read_text(encoding='utf-8'))
        seed['settings']['environment']='production'
        seed['settings']['source_restrictions']=(base.setting('source_restrictions') or {}) | (source.setting('source_restrictions') or {})
        projects=[p for p in source.rows('projects') if p['id']=='villa-dr']
        assets=[a for a in source.rows('assets') if a['project_id']=='villa-dr' and a['data'].get('origin')=='public_web']
        if not projects or not assets:raise ValueError('missing_cloud_public_assets')
        for p in projects:
            p['data'].update(ai_processing_allowed=True,test_only=False)
            for d in p['data']['template'].values():
                d['attribution']=d['attribution'].replace('MOCK 内部测试研究｜','')
                d['generation_mode']='source_reference_for_live_ai'
        for a in assets:
            a['data'].update(ai_processing_allowed=True)
            shutil.copyfile(source.root/a['data']['path'],target/a['data']['path'])
        seed.update(projects=projects,assets=assets,facts=[f for f in source.rows('facts') if f['project_id']=='villa-dr'],licenses=[],history=base.rows('history'))
        (target/'seed.json').write_text(json.dumps(seed,ensure_ascii=False),encoding='utf-8')
        shutil.copytree(root/'rules',target/'rules',dirs_exist_ok=True)
        app=PreparationRuntime(target);app.seed(target/'seed.json');app.pause(False)
        app.config.update(ai_enabled=True,publishing_disabled=True,autonomy='human_approval')
        app.config_path.write_text(dump(app.config),encoding='utf-8')
        config={'daily_tokens':600000,'weekly_tokens':600000,'max_output_tokens':12000,
                'maximum_attempts':1,'primary_only':True,'reasoning_effort':{'fast':'medium','main':'medium','reasoning':'medium'},
                'timeout_seconds':60,'max_images':6,'daily_cost':5,'weekly_cost':5,
                'verified_image_token_upper_bound':12000,
                'unknown_price_policy':'user_authorized_token_frequency_supplier_cap',
                'supplier_enforced_total_usd':5,'budget_basis':'user_confirmed_dedicated_key_cap_no_auto_refill',
                'prices_per_million':{}}
        (target/'ai_config.json').write_text(dump(config),encoding='utf-8')
        return app
    finally:base.close();source.close()


def execute(root):
    if os.environ.get('LIVE_AI_CAP_CONFIRMED')!='5':raise ValueError('supplier_cap_confirmation_missing')
    if not os.environ.get('AI_API_KEY'):raise ValueError('pending_ai_key')
    app=initialize(root);now=datetime.now(timezone.utc);report={}
    app.ai_call_options={'manual_override':True,'trigger_source':'manual','content_id':'MH-VILLA-DR'}
    try:
        schema(app)
        sse_retry=os.environ.get('LIVE_AI_RETRY_SSE_FIX')=='1'
        budget_resume=os.environ.get('LIVE_AI_RESUME_BUDGET_10')=='1'
        preparation_fix=budget_resume and os.environ.get('LIVE_AI_PREPARATION_FIX')=='1'
        review_only=preparation_fix and os.environ.get('LIVE_AI_REVIEW_ONLY')=='1'
        review_edits=review_only and os.environ.get('LIVE_AI_REVIEW_EDITS')=='1'
        budget_twenty=review_edits and os.environ.get('LIVE_AI_RESUME_BUDGET_20')=='1'
        total_cap=20 if budget_twenty else 10
        authorized_retry=os.environ.get('LIVE_AI_RETRY_JSON_FIX')=='1' or sse_retry or budget_resume
        retry_marker='budget_10_resume_attempted' if budget_resume else ('sse_input_fix_attempted' if sse_retry else 'json_input_fix_attempted')
        if preparation_fix:retry_marker='budget_10_preparation_fix_attempted'
        if review_only:retry_marker='frequency_review_only_attempted'
        if review_edits:retry_marker='independent_review_edits_attempted'
        if budget_twenty:retry_marker='budget_20_appearance_review_attempted'
        if app.db.execute('SELECT 1 FROM ai_calls').fetchone() and not authorized_retry:raise ValueError('dry_run_already_attempted_manual_review_required')
        if authorized_retry:
            if app.setting(retry_marker):raise ValueError('json_input_fix_already_attempted')
            from cloud_v1 import hydrate
            hydrate(app)  # Restore only original hash-verified public image bytes.
            with app.db:app.db.execute('INSERT INTO settings VALUES(?,?)',(retry_marker,'true'))
            app.ai_call_options['force_regenerate']=True

        adapter=None
        if budget_resume:
            config=json.loads((app.root/'ai_config.json').read_text(encoding='utf-8'))
            config=authorized_budget_config(config,total_cap)
            (app.root/'ai_config.json').write_text(dump(config),encoding='utf-8')
            # Keep supplier_enforced_total_usd factual: the supplier-side setting
            # has not been changed here. Its smaller cap may still reject calls.
            app.ai_call_options['force_regenerate']=False
            class ResumeAdapter(ResponsesAdapter):
                def call(self,task,*args,**kwargs):
                    self.upstream_attempt_limit=2 if task=='editor' else 3
                    if task=='editor':kwargs['force_regenerate']=not preparation_fix
                    if review_only and task in ('screen','editor'):
                        kwargs.update(cache_only=True,force_regenerate=False)
                    if task in ('editor','review'):
                        args=list(args)
                        args[3]=preparation_instruction(task,args[3])
                    if review_edits and task=='review':
                        args[3]+=''' Review the revised private draft, not permission to publish. Independently check every remaining material or functional claim. The exact earlier reviewer-requested edits were applied; do not assume they are sufficient.
For this needs_approval preparation stage, issues contains preparation-blocking errors: unsupported facts, explicit duplicates against available history, banned sources, privacy, brand or image-text errors.
Report missing full-account historical image fingerprints, publication rights, human approval and platform integration separately as publication_limits; these remain unresolved publication prerequisites, never satisfied or waived. Missing analytics means insufficient_data, never a proven strategy. Do not claim complete historical deduplication. Set approved true only if no preparation-blocking errors remain; otherwise false.'''
                    value,ids=super().call(task,*args,**kwargs)
                    if review_edits and task=='editor':
                        revised=apply_verified_review_edits(value,appearance_only=budget_twenty)
                        with self.app.db:self.app.event('review_requested_editorial_edits',{'source_review_call':('32d4aa05a49242b9847576ae8c9490bf' if budget_twenty else 'cbf5293247ca46d9949eb51d9acd876c'),'original_hash':digest(value),'revised_hash':digest(revised),'original':value,'revised':revised,'model_regenerated':False})
                        value=revised
                    return value,ids
            adapter=ResumeAdapter(app)
            with app.db:app.event('temporary_dry_run_budget',{'total_cap':total_cap,'prior_cap':(10 if budget_twenty else 5),'publishing_enabled':False})

        report={'provider_label':'万闪X20','provider':os.environ['AI_PROVIDER'],'base_url':os.environ['AI_BASE_URL'],
                'model_config':{x:os.environ.get('MODEL_'+x.upper()) for x in ('fast','main','reasoning')},
                'real_publishing_enabled':False,'supplier_cap_usd':5,'cost_status':'unknown_until_supplier_billing_verified'}
        if budget_resume:report['dry_run_total_cap_usd']=total_cap
        scope=('authorized-budget-10-preparation' if preparation_fix else 'authorized-budget-10') if budget_resume else None
        if review_only:scope='authorized-review-frequency'
        if review_edits:scope='authorized-review-edits'
        if budget_twenty:scope='authorized-budget-20-appearance-review'
        daily=run(app,now,adapter=adapter,retry=authorized_retry and not budget_resume,resume_scope=scope);report['daily']=daily
        if daily['state']!='completed':return report
        decision=app.db.execute('SELECT result FROM ai_decisions WHERE id=?',(daily['decision_id'],)).fetchone()
        result=json.loads(decision[0]);report['decision']=result
        if not result.get('selected_project') or not result.get('independent_review',{}).get('approved') or result.get('independent_review',{}).get('issues'):
            report.update(status='blocked',reason='independent_review_not_passed')
            return report
        report['strategy_analysis']={'state':'insufficient_data','reason':'no_real_published_performance'} if budget_resume else run(app,now,task='weekly')
        cid='MH-'+result['selected_project'].upper()
        report['review']={p:app.review(cid,p) for p in ('douyin','xiaohongshu')}
        report['preview']={p:app.latest(cid,p)['data'] for p in ('douyin','xiaohongshu')}
        report['status']='production_complete' if all(r['status'] in ('rights_pending','production_complete','needs_approval') for r in report['review'].values()) else 'blocked'
        assert app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0]==0
        return report
    finally:
        report['usage']=usage(app,now)
        report['calls']=[dict(r) for r in app.db.execute('SELECT c.*,d.base_url,d.reasoning_effort,d.reasoning_tokens,d.latency_ms,d.attempt,d.fallback,d.cost_source FROM ai_calls c LEFT JOIN ai_call_details d ON c.id=d.call_id')]
        from ai_guardrails import SHANGHAI
        for call in report['calls']:
            call['time_shanghai']=datetime.fromisoformat(call['at']).astimezone(SHANGHAI).isoformat()
            a=app.db.execute('SELECT * FROM ai_call_admission WHERE call_id=?',(call['id'],)).fetchone()
            call['admission']=dict(a) if a else None
            if call['admission']:call['admission'].pop('result',None)
        (app.root/'live_acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        app.close()
        # Failed and unknown attempts persist too; rerunning cannot erase spend.
        GitHubBranchStore().save(export_state(root))
        print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':execute(Path('runtime'))
