"""Record Owner-confirmed publication and measured performance; never publishes."""
import hashlib,json
from datetime import datetime,timezone
from urllib.parse import urlparse
from content_os import dump,utcnow
from pipeline import Runtime,iso,parse
from persistence import GitHubBranchStore,export_state

HOSTS={'douyin':('douyin.com','iesdouyin.com'),'xiaohongshu':('xiaohongshu.com','xhslink.com')}

def receipt(app,request):
    if app.environment!='production' or app.config.get('publishing_disabled') is not True:raise ValueError('manual_receipt_requires_production_publish_lock')
    cid,platform=request.get('content_id'),request.get('platform');url=request.get('url','')
    if platform not in HOSTS or not isinstance(cid,str):raise ValueError('invalid_manual_receipt_target')
    parsed=urlparse(url)
    if parsed.scheme!='https' or not parsed.hostname or not any(parsed.hostname==h or parsed.hostname.endswith('.'+h) for h in HOSTS[platform]):raise ValueError('manual_receipt_url_domain_invalid')
    published=parse(request.get('published_at',''))
    if published>datetime.now(timezone.utc):raise ValueError('manual_receipt_time_in_future')
    slot=app.db.execute("SELECT project_id FROM weekly_slots WHERE content_id=? AND status IN ('production_complete','rights_pending','needs_approval','ready_to_publish')",(cid,)).fetchone()
    if not slot:raise ValueError('manual_receipt_requires_completed_content')
    review=app.review(cid,platform,False)
    if review.get('internal_production_status')!='complete' or review.get('hard_blocks'):raise ValueError('manual_receipt_requires_passed_independent_review')
    rev=app.latest(cid,platform);account=app.account(platform)['handle'];ext=request.get('external_id') or None
    prior=app.db.execute('SELECT * FROM publish_jobs WHERE content_id=? AND platform=? AND account=?',(cid,platform,account)).fetchone()
    if prior and prior['state']=='published':
        if prior['permalink']==url and prior['published_at']==iso(published):return prior['id']
        raise ValueError('manual_receipt_already_recorded')
    binding=review['binding'];now=utcnow()
    with app.db:
        if prior:
            if prior['state'] in ('submitting','unknown','platform_review'):raise ValueError('manual_receipt_conflicts_with_active_publish_job')
            job_id=prior['id']
            app.db.execute("UPDATE publish_jobs SET state='published',external_id=?,permalink=?,published_at=?,error=NULL,lease_until=NULL,worker=NULL WHERE id=?",(ext,url,iso(published),job_id))
        else:
            key='manual-owner:'+hashlib.sha256(f'{cid}|{platform}|{url}|{iso(published)}'.encode()).hexdigest()
            cur=app.db.execute("INSERT INTO publish_jobs(content_id,platform,account,version,binding,environment,state,due_at,idempotency_key,external_id,permalink,published_at) VALUES(?,?,?,?,?,'production','published',?,?,?,?,?)",(cid,platform,account,rev['version'],binding,iso(published),key,ext,url,iso(published)))
            job_id=cur.lastrowid
        content=app.db.execute('SELECT project_id,topic FROM contents WHERE id=?',(cid,)).fetchone()
        hashes=[a['data']['sha256'] for a in app.rows('assets') if a['id'] in rev['data']['asset_ids']]
        p=next(x['data'] for x in app.rows('projects') if x['id']==content['project_id'])
        h={'title':rev['data']['title'],'topic':content['topic'],'topic_family':p.get('topic_family',content['topic']),'project_id':content['project_id'],'asset_hashes':hashes,'perceptual_hashes':[],'cover_asset':rev['data']['cover_asset'],'cover_type':p.get('cover_type','overall'),'asset_type':'render','format':'image_album','published_at':iso(published),'external_id':ext,'permalink':url,'source':'production','receipt_origin':'owner_manual','owner_id':request.get('actor')}
        app.db.execute('INSERT OR REPLACE INTO history VALUES(?,?,?)',('runtime-'+str(job_id),platform,dump(h)))
    from learning import sync
    sync(app)
    return job_id

def metrics(app,request):
    if app.environment!='production' or app.config.get('publishing_disabled') is not True:raise ValueError('manual_metrics_requires_production_publish_lock')
    job=app.db.execute('SELECT * FROM publish_jobs WHERE id=? AND state="published"',(request.get('job_id'),)).fetchone()
    if not job:raise ValueError('metrics_require_published_receipt')
    from analytics import save_snapshot,analyze,WINDOWS
    window=request.get('window');data=request.get('data')
    if window not in WINDOWS or not isinstance(data,dict):raise ValueError('invalid_metrics_request')
    data={**data,'source':'official','owner_actor':request.get('actor')}
    data.setdefault('denominator','views');data.setdefault('traffic_type','organic')
    save_snapshot(app,job,window,data,parse(request.get('collected_at') or utcnow()))
    report=analyze(app,parse(request.get('collected_at') or utcnow()),apply_mock=False)
    from learning import review_all
    review_all(app)
    return {'job_id':job['id'],'window':window,'sample_count':report.get('sample_count',0)}

def process(root,request,request_id,kind):
    from model_adapter import schema as ai_schema
    app=Runtime(root/'live_ai')
    try:
        ai_schema(app)
        app.db.execute('CREATE TABLE IF NOT EXISTS manual_feedback_requests(request_id TEXT PRIMARY KEY,kind TEXT NOT NULL,payload_hash TEXT NOT NULL,result TEXT NOT NULL,created_at TEXT NOT NULL)')
        payload_hash=hashlib.sha256(dump(request).encode()).hexdigest()
        old=app.db.execute('SELECT * FROM manual_feedback_requests WHERE request_id=?',(request_id,)).fetchone()
        if old:
            if old['kind']!=kind or old['payload_hash']!=payload_hash:raise ValueError('manual_feedback_request_conflict')
            return json.loads(old['result'])
        result={'job_id':receipt(app,request)} if kind=='publish_receipt' else metrics(app,request)
        with app.db:app.db.execute('INSERT INTO manual_feedback_requests VALUES(?,?,?,?,?)',(request_id,kind,payload_hash,dump(result),utcnow()))
        return result
    finally:app.close()

if __name__=='__main__':
    import argparse
    from pathlib import Path
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path('runtime'));p.add_argument('--request',type=Path,required=True);a=p.parse_args()
    request=json.loads(a.request.read_text(encoding='utf-8'));result=process(a.root,request['payload'],request['request_id'],request['kind'])
    GitHubBranchStore().save(export_state(a.root));print(json.dumps(result,separators=(',',':')))
