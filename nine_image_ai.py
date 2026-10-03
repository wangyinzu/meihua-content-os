"""Bounded changed-project continuation through the existing Model Adapter, five calls maximum absent retries."""
import json,os,hashlib,urllib.request,urllib.error
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from content_os import dump,utcnow
from live_ai_dry_run import PreparationRuntime,preparation_instruction
from model_adapter import ResponsesAdapter,schema,usage,AIUnavailable
from ai_decision import context,visuals,validate_editor,save_decision,POLICY
from image_policy import assess,migrate
from persistence import GitHubBranchStore,export_state
from public_assets import PublicClient,Page,canonical
from raw_response_diagnostic import sanitize,capture_body
from response_diagnostic import request_summary
from retry_sse_ai import CapturedResponse

VISUAL_PROMPT=POLICY+" Analyze these exact images. Return assets: [{asset_id, description, quality_ok:boolean, project_relevant:boolean, coverage_role, near_duplicate_with:[]}]. Distinguish observable appearance from facts. Mark false if low quality/unrelated. Do not infer factual project data."
REVIEW_INSTRUCTION='''Review only these two dimensions: (1) whether the supplied copy clearly contradicts the actual selected images attached in this request, such as calling a photograph a rendering, describing an interior as an exterior, or claiming a prominent visible feature that is contradicted by the images; (2) whether the supplied copy is complete, clear, coherent, and adequate as an internal draft, without obvious fragments, repetition, confusion, or poor expression. Compare each copy only with attached images whose IDs appear in that copy's selected_asset_ids. Do not require every image to depict every sentence; flag only clear contradictions, not details absent from this request's subset. Do not investigate or judge source attribution, project facts, commercial rights, rights_pending, Owner approval, redistribution permission, platform rules, platform order, or differences between copies. Do not include any of those out-of-scope matters in issues, and do not reject the copy because of them. Return approved:boolean, issues:[{category:"image_text_mismatch"|"content_quality", message:string, asset_ids:string[]}], reason:string, confidence:number, and reviewed_asset_ids exactly matching visible_asset_ids. approved must reflect only the two allowed dimensions.'''


def batches(items,size=5):
    return [items[i:i+size] for i in range(0,len(items),size)]


def check_visual(result,ids):
    rows=result.get('assets')
    if not isinstance(rows,list) or {x.get('asset_id') for x in rows}!=set(ids) or len(rows)!=len(ids):raise AIUnavailable('visual_evidence_coverage_mismatch')
    if any(x.get('quality_ok') is not True or x.get('project_relevant') is not True or not isinstance(x.get('description'),str) for x in rows):raise AIUnavailable('visual_quality_or_relevance_rejected')
    return rows


def normalize_review(review):
    if not isinstance(review,dict):raise AIUnavailable('invalid_independent_review')
    if 'copies' not in review:
        copies=None
    else:
        copies=review.get('copies')
    if copies is not None:
        if not isinstance(copies,list) or [x.get('copy_id') for x in copies if isinstance(x,dict)]!=['copy_1','copy_2'] or len(copies)!=2:
            raise AIUnavailable('invalid_independent_review')
        covered=[];issues=[];confidences=[];approved=[]
        for copy in copies:
            if type(copy.get('approved')) is not bool or not isinstance(copy.get('issues'),list):
                raise AIUnavailable('invalid_independent_review')
            if any(not isinstance(issue,dict) or not isinstance(issue.get('category'),str) for issue in copy['issues']):
                raise AIUnavailable('invalid_independent_review')
            if copy['approved'] is False and not copy['issues']:
                raise AIUnavailable('invalid_independent_review')
            ids=copy.get('reviewed_asset_ids')
            if not isinstance(ids,list) or any(not isinstance(x,str) for x in ids):
                raise AIUnavailable('independent_review_coverage_missing')
            if len(ids)!=len(set(ids)):raise AIUnavailable('independent_review_coverage_mismatch')
            covered.append(ids)
            issues.extend(dict(issue,copy_id=copy['copy_id']) for issue in copy['issues'])
            approved.append(copy['approved'])
            if type(copy.get('confidence')) in (int,float):confidences.append(copy['confidence'])
        if set(covered[0])!=set(covered[1]):raise AIUnavailable('independent_review_coverage_mismatch')
        return {'approved':all(approved),'issues':issues,'reviewed_asset_ids':covered[0],
                'confidence':min(confidences) if confidences else 0}
    return review


def blocking_review_issues(review):
    review=normalize_review(review)
    issues=review.get('issues')
    if type(review.get('approved')) is not bool or not isinstance(issues,list):raise AIUnavailable('invalid_independent_review')
    if any(not isinstance(issue,dict) or not isinstance(issue.get('category'),str) for issue in issues):
        raise AIUnavailable('invalid_independent_review')
    if review['approved'] is False and not issues:raise AIUnavailable('invalid_independent_review')
    return [issue for issue in issues if isinstance(issue,dict) and
            issue.get('category') in ('image_text_mismatch','content_quality')]


def combine_reviews(reviews,expected):
    covered=[]
    for r in reviews:
        r=normalize_review(r)
        if blocking_review_issues(r):
            raise AIUnavailable('independent_review_not_passed')
        if not isinstance(r.get('reviewed_asset_ids'),list):raise AIUnavailable('independent_review_coverage_missing')
        covered+=r['reviewed_asset_ids']
    if len(covered)!=len(set(covered)) or set(covered)!=set(expected):raise AIUnavailable('independent_review_coverage_mismatch')
    return {'approved':True,'issues':[],'reason':'No in-scope image-text or copy-quality issue found.',
            'reviewed_asset_ids':covered,'confidence':min(r.get('confidence',0) for r in reviews)}


def review_payload(result,batch):
    return {'copies':[{'copy_id':f'copy_{i}','title':draft.get('title',''),'body':draft.get('body',''),
                       'hashtags':draft.get('hashtags',[]),'selected_asset_ids':draft['asset_ids']}
                      for i,draft in enumerate(result['platforms'].values(),1)],
            'visible_asset_ids':[a['id'] for a in batch]}


def resume_call(adapter,task,tier,context,now,instruction,images=None,**options):
    """Reuse success; resume verified transient failures, at most three attempts per run."""
    try:return adapter.call(task,tier,context,now,instruction,images,**options)
    except AIUnavailable as exc:
        if str(exc)!='prior_call_failed_or_unknown':raise
    from ai_guardrails import plan,ALIASES
    opts=dict(getattr(adapter.app,'ai_call_options',{}));opts.update(options)
    admission=plan(adapter.app,ALIASES.get(task,task),tier,os.environ['AI_PROVIDER'],os.environ['MODEL_'+tier.upper()],instruction,context,images or [],adapter.config,opts)
    rows=adapter.app.db.execute('SELECT c.state,c.error_code,c.run_id,d.error_detail FROM ai_call_admission a JOIN ai_calls c ON c.id=a.call_id LEFT JOIN ai_call_details d ON d.call_id=c.id WHERE a.cache_key=? ORDER BY c.at DESC',(admission['cache_key'],)).fetchall()
    if rows and rows[0]['state']=='failed' and (rows[0]['error_code'] or '').startswith('provider_hard_quota:'):
        raise AIUnavailable(rows[0]['error_code'],'HTTPError')
    if not rows or rows[0]['state']!='failed' or rows[0]['error_code'] not in ('http_429','http_502','http_503','http_504','upstream_error','TimeoutError','URLError'):
        raise AIUnavailable('prior_call_not_safe_to_retry')
    attempts=sum(row['run_id']==admission['run_id'] for row in rows)
    if attempts>=3:raise AIUnavailable('transient_resume_attempts_exhausted')
    delay=2**max(1,attempts)
    detail=json.loads(rows[0]['error_detail']) if rows[0]['error_detail'] else {}
    if detail.get('retry_after_seconds') and detail.get('received_at'):
        remaining=detail['retry_after_seconds']-(datetime.now(timezone.utc)-datetime.fromisoformat(detail['received_at'])).total_seconds()
        if remaining>120:raise AIUnavailable('provider_retry_wait_limit')
        delay=max(delay,remaining)
    adapter.sleep(delay)
    with adapter.app.db:adapter.app.event('bounded_transient_resume',{'task':task,'prior_attempts':attempts,'run_id':admission['run_id'],'error':rows[0]['error_code'],'sleep_seconds':delay,'successful_results_reused':True})
    return adapter.call(task,tier,context,now,instruction,images,force_regenerate=True,**options)


def execute(root):
    if os.environ.get('NINE_IMAGE_PERIOD_BUDGET_25')!='1':raise ValueError('period_budget_authorization_required')
    root=Path(root);app=PreparationRuntime(root/'live_ai');report={'status':'blocked','real_publishing_enabled':False};now=datetime.now(timezone.utc)
    try:
        schema(app);migrate(app)
        cfg=json.loads((app.root/'ai_config.json').read_text(encoding='utf-8'));prior=dict(cfg)
        cfg.update(daily_cost=25,weekly_cost=25,dry_run_total_cost=25)
        (app.root/'ai_config.json').write_text(dump(cfg),encoding='utf-8')
        with app.db:app.event('nine_image_period_budget_authorized',{'prior':prior,'current':cfg,'authorization':'user approved temporary day/week/cumulative 25 for current nine-image acceptance only'})
        notes=json.loads(Path('nine_image_visual_notes.json').read_text(encoding='utf-8'))
        pid=next(p['id'] for p in app.rows('projects') if canonical(p['data'].get('source',''))==notes['project_source'])
        project=next(p['data'] for p in app.rows('projects') if p['id']==pid)
        from cloud_v1 import hydrate
        restore_ids={a['id'] for a in app.rows('assets') if a['project_id']==pid and not a['data'].get('editorial_exclusion') and not any(a['data']['sha256'].startswith(n['sha256_prefix']) for n in notes['exclusions'])}
        hydrate(app,restore_ids)
        client=PublicClient();_,_,page_bytes=client.get(project['source']);page=Page(project['source'],page_bytes.decode('utf-8','replace'));text=' '.join(page.text)
        if page.label.lower()!='villa ha' or 'Pictures © Eugeni Pons' not in text:raise ValueError('source_fact_evidence_changed')
        facts=[('name','项目名称：Villa HA。','villa ha'),('medium','媒介：实景摄影。','Pictures © Eugeni Pons'),('photographer','摄影：Eugeni Pons。','Pictures © Eugeni Pons')]
        observations=[]
        with app.db:
            for key,value,excerpt in facts:
                fid=pid+':'+key;observations.append({'fact_id':fid,'text':value})
                app.db.execute('INSERT OR IGNORE INTO facts VALUES(?,?,?)',(fid,pid,dump({'value':value,'verified':True,'source':project['source'],'evidence_type':'official_page_explicit_text','excerpt':excerpt,'page_sha256':hashlib.sha256(page_bytes).hexdigest()})))
            for a in app.rows('assets'):
                if a['project_id']!=pid:continue
                for note in notes['exclusions']:
                    if a['data']['sha256'].startswith(note['sha256_prefix']):
                        a['data']['editorial_exclusion']={'reason':note['reason'],'reviewer':notes['reviewer'],'sha256':a['data']['sha256']}
                        app.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(a['data']),a['id']))
            project.update(medium='photography',observations=observations,ai_processing_allowed=True,template=None,
                           attribution='案例分享｜Villa HA 建筑与室内实景摄影\n摄影：Eugeni Pons\n图片来源：JUMA architects 官网',title='空间层次 X 光线延续')
            app.db.execute('UPDATE projects SET data=? WHERE id=?',(dump(project),pid))
            app.event('preliminary_visual_exclusion',notes)
        pool=[a for a in app.rows('assets') if a['project_id']==pid]
        valid=set(assess(app,pool,pid)['accepted_ids'])
        pool=[a for a in pool if a['id'] in valid]
        # Keep a bounded diverse-orientation working set; unselected originals stay in the library.
        pool.sort(key=lambda a:(a['data']['pixels'][0]<a['data']['pixels'][1],a['data'].get('order',99),a['id']))
        working={a['id'] for a in pool[:10]}
        with app.db:
            for a in pool:
                a['data']['ai_processing_allowed']=a['id'] in working
                app.db.execute('UPDATE assets SET data=? WHERE id=?',(dump(a['data']),a['id']))
            app.event('bounded_visual_working_set',{'project_id':pid,'asset_ids':sorted(working),'basis':'eligible originals; landscape and portrait coverage; max ten; remaining originals retained'})
        cid=app.generate(pid)
        if not cid:raise ValueError('candidate_template_missing')
        data=context(app);candidate=next(p for p in data['eligible_projects'] if p['id']==pid)
        # At most ten genuinely different eligible originals, not synthetic variants.
        if not 9<=len(candidate['assets'])<=10:raise ValueError('candidate_requires_further_bounded_curation')
        check=assess(app,[a for a in app.rows('assets') if a['id'] in {x['id'] for x in candidate['assets']}],pid)
        if check['effective_count']<9 or check['rejected']:raise ValueError('candidate_material_gate_failed')
        app.ai_call_options={'manual_override':True,'trigger_source':'manual','content_id':cid,'force_regenerate':False}
        adapter=ResponsesAdapter(app);calls=[];observations=[]
        for batch in batches(candidate['assets']):
            visual_context={'project_id':pid,'facts':candidate['facts'],'assets':batch,'scope':'private draft; visible interpretation only; no company participation'}
            result,ids=resume_call(adapter,'visual_analysis','main',visual_context,now,VISUAL_PROMPT,visuals(app,dict(candidate,assets=batch),5))
            observations+=check_visual(result,[x['id'] for x in batch]);calls+=ids
        editor_context=dict(data,visual_analysis=observations,visually_available_projects=[pid])
        instruction=preparation_instruction('editor',POLICY+" Choose the provided sufficient candidate. Return selected_project,candidates,rejected,reason,risks,confidence,visual_analysis,platforms. Both platform drafts must contain all template fields; keep attribution/source/fact_ids/rule_version. Each platform must select exactly 9 distinct images from the supplied pool, independently choose order and cover. Do not select near-duplicate views. Default coverage: overall, core spaces, details, supplementary views; explain project-specific adjustment. Generate independent restrained Chinese text with title A X B and five hashtags. These are PHOTOGRAPHS, never call them renderings. Use appearance-only Chinese such as 浅色表面、暖木色、条纹、明暗; do not assert unverified stone/brick/wood species, construction methods, transparency performance or room functions. Explain only what the supplied visual evidence actually supports. Existing template text is reference only. Use evidence, history and memory, not imagined performance.")
        result,ids=resume_call(adapter,'editor','main',editor_context,now,instruction);calls+=ids
        validate_editor(result,editor_context)
        if any(len(d['asset_ids'])!=9 for d in result['platforms'].values()):raise AIUnavailable('exact_nine_required_for_acceptance')
        selected=set(x for d in result['platforms'].values() for x in d['asset_ids']);reviews=[]
        for batch in batches([a for a in candidate['assets'] if a['id'] in selected]):
            review_context=review_payload(result,batch)
            prompt=REVIEW_INSTRUCTION
            review,ids=resume_call(adapter,'review','main',review_context,now,prompt,visuals(app,dict(candidate,assets=batch),5),critical=True);calls+=ids
            if set(review.get('reviewed_asset_ids',[]))!={x['id'] for x in batch}:raise AIUnavailable('review_batch_coverage_mismatch')
            reviews.append(review)
        result['independent_review']=combine_reviews(reviews,selected)
        decision=save_decision(app,'daily',data,result,calls,now)
        for pl,draft in result['platforms'].items():app.add_revision(cid,pl,draft)
        report.update(decision_id=decision,decision=result,review={pl:app.review(cid,pl) for pl in ('douyin','xiaohongshu')},preview=result['platforms'],call_ids=calls)
        report['status']='production_complete' if all(r['status'] in ('rights_pending','production_complete','needs_approval') for r in report['review'].values()) else 'blocked'
        assert app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0]==0
    except Exception as e:
        report['error']=sanitize(str(e)) if isinstance(e,(AIUnavailable,ValueError,StopIteration)) else type(e).__name__
    finally:
        report['usage']=usage(app,datetime.now(timezone.utc))
        report['calls']=[dict(r) for r in app.db.execute('SELECT c.*,d.reasoning_effort,d.reasoning_tokens,d.latency_ms,d.attempt,d.fallback FROM ai_calls c LEFT JOIN ai_call_details d ON c.id=d.call_id')]
        with app.db:app.event('nine_image_real_ai_result',report)
        app.close();GitHubBranchStore().save(export_state(root))
        (root/'nine_image_real_acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report


def main():
    captures=[];original=urllib.request.build_opener
    class Capture:
        def __init__(self,opener):self.opener=opener
        def open(self,req,**kwargs):
            if req.full_url!=os.environ['AI_BASE_URL'].rstrip('/')+'/responses':return self.opener.open(req,**kwargs)
            entry={'request_payload_summary':request_summary(json.loads(req.data)),'endpoint':req.full_url};captures.append(entry)
            try:return CapturedResponse(self.opener.open(req,**kwargs),entry)
            except urllib.error.HTTPError as exc:capture_body(entry,exc,exc.read(2_000_001));raise
    try:
        with patch('urllib.request.build_opener',side_effect=lambda *a,**k:Capture(original(*a,**k))):report=execute(Path('runtime'))
    finally:
        safe=sanitize(captures);Path('runtime/nine_image_response_capture.json').write_text(json.dumps(safe,ensure_ascii=False,indent=2),encoding='utf-8')
        app=PreparationRuntime(Path('runtime/live_ai'))
        try:
            with app.db:app.event('nine_image_safe_http_capture',{'requests':safe})
        finally:app.close()
        GitHubBranchStore().save(export_state(Path('runtime')))
    print(json.dumps({'status':report['status'],'error':report.get('error'),'new_requests':len(captures)},ensure_ascii=False))
    if report['status'] not in ('production_complete','needs_approval'):raise SystemExit(2)

if __name__=='__main__':main()
