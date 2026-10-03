"""Bounded public-page discovery and unchanged image downloads, Mock only."""
import argparse
import hashlib
import io
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.request
import urllib.robotparser
import uuid
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from PIL import Image
from content_os import dump, utcnow
from fixtures import dhash
from architecture_source_registry import active_source_urls

AGENT = 'MeihuaContentOS-Research/1.0'
DEFAULT = {'enabled': False, 'sources': active_source_urls()+['https://jumaarchitects.be/en/projects', 'https://www.archdaily.com',
           'https://www.dezeen.com/architecture/', 'https://www.designboom.com/architecture/',
           'https://architizer.com/projects/', 'https://divisare.com/villas', 'https://divisare.com/single-family-houses',
           'https://archinect.com/home/projects', 'https://worldarchitecture.org/',
           'https://www.e-architect.com/projects', 'https://www.metalocus.es/en'],
           'projects_per_run': 2, 'pages_per_source': 4, 'images_per_project': 16,
           'min_long_edge': 1600, 'max_inventory_projects': 30, 'daily_download_mb': 96}

def inventory_status(app):
    """Separate internal production candidates from Owner-cleared publication inventory."""
    from image_policy import assess
    candidates=[];cleared=[];restrictions=app.setting('source_restrictions') or {}
    for p in app.rows('projects'):
        assets=[a for a in app.rows('assets') if a['project_id']==p['id']]
        facts=[f for f in app.rows('facts') if f['project_id']==p['id'] and f['data'].get('verified') is True and f['data'].get('source')]
        restricted=(canonical(p['data'].get('source','')) in restrictions or any(
            a['data'].get('usage_restriction') in ('explicit_prohibition','paid_license_required','takedown') or
            canonical(a['data'].get('source_page',a['data'].get('source_url',''))) in restrictions for a in assets))
        if facts and not restricted and assess(app,assets,p['id']).get('effective_count',0)>=9:
            candidates.append(p['id'])
            if all(app.publish_rights_status(p['id'],platform)['status']=='publish_cleared' for platform in ('douyin','xiaohongshu')):cleared.append(p['id'])
    level='Healthy' if len(candidates)>=30 else ('Low' if len(candidates)>=15 else 'Critical')
    return {'level':level,'qualified_projects':len(candidates),'production_candidate_inventory':len(candidates),
            'publish_cleared_inventory':len(cleared),'candidate_project_ids':candidates,
            'publish_cleared_project_ids':cleared,'checked_at':utcnow()}

def checkpoint_path(app): return app.root/'public_collection_checkpoint.json'

def _discard_project_assets(app,project_id):
    """Remove media bytes and asset rows while preserving referenced audit history."""
    assets=[a for a in app.rows('assets') if a['project_id']==project_id]
    for asset in assets:
        path=(app.root/asset['data'].get('path','')).resolve()
        if path.is_relative_to((app.root/'media').resolve()) and path.is_file():path.unlink()
    with app.db:
        app.db.execute('DELETE FROM assets WHERE project_id=?',(project_id,))

def _discard_incomplete_project(app,project_id):
    """Remove rows for a new candidate before downstream content can reference it."""
    _discard_project_assets(app,project_id)
    with app.db:
        app.db.execute('DELETE FROM facts WHERE project_id=?',(project_id,))
        app.db.execute('DELETE FROM projects WHERE id=?',(project_id,))
        app.event('public_candidate_discarded',{'project_id':project_id,'reason':'nine_image_gate_failed'})

def _requeue_missing_active_media(app,processed,active_hosts):
    """A durable DB may outlive a failed media-cache upload; retry only those missing bytes."""
    for project in list(app.rows('projects')):
        data=project['data'];source=canonical(data.get('source',''))
        if not data.get('public_collection') or urlsplit(source).netloc not in active_hosts:continue
        assets=[a for a in app.rows('assets') if a['project_id']==project['id']]
        missing=[a for a in assets if not (app.root/a['data'].get('path','')).is_file()
                 and a['data'].get('durable_store')!='private_github_release_v1']
        if missing:
            with app.db:
                app.db.executemany('DELETE FROM assets WHERE id=?',[(a['id'],) for a in missing])
        if not assets or missing:processed.discard(source)

RESTRICTIONS = re.compile(r'禁止转载|不得转载|禁止商业使用|不得用于商业|付费授权|未经.{0,12}许可.{0,12}(?:不得|禁止)|'
    r'no\s+(?:reproduction|republication|commercial use)|(?:reproduction|commercial use|republication).{0,60}(?:prohibited|not permitted)|'
    r'not\s+(?:be\s+)?(?:reproduced|republished).{0,70}(?:permission|consent)|paid\s+licen[cs]e|licen[cs](?:e|ing)\s+fee', re.I)


def restrict_source(app, source, reason, evidence):
    if reason not in ('explicit_prohibition','paid_license_required','takedown') or not evidence:
        raise ValueError('restriction_evidence_required')
    blocked=app.setting('source_restrictions') or {}
    blocked[canonical(source)]={'reason':reason,'evidence':evidence,'at':utcnow()}
    with app.db:
        app.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('source_restrictions',dump(blocked)))
        app.event('source_restricted',{'source':source,'reason':reason})


class HTMLSourceAdapter:
    """Each site may replace discovery/parsing without changing storage or gates."""
    def discover(self,client,url,limit,pages=4,index_queue=None,index_visited=None):
        return discover(client,url,limit,pages,index_queue,index_visited)
    def parse(self,url,html):return Page(url,html)


class JumaSourceAdapter(HTMLSourceAdapter):
    def parse(self,url,html):
        page=Page(url,html)
        # Prefer only original gallery URLs actually present in the page. Never
        # invent image IDs or count alternate sizes/share-button URLs as assets.
        originals=[u for u in page.images if '/project_images/image/' in urlsplit(u).path]
        if originals:page.images=list(dict.fromkeys(originals))
        return page


class EArchitectSourceAdapter(HTMLSourceAdapter):
    def discover(self,client,url,limit):
        final,kind,raw=client.get(url)
        if kind not in ('text/html','application/xhtml+xml'):raise ValueError('not_html')
        page=Page(final,raw.decode('utf-8','replace'));host=urlsplit(final).netloc;links=[]
        excluded={'architecture-news','world-buildings','architects','architecture-competitions','architecture-events',
                  'architecture-walking-tours','architectural-products','articles','contact','projects'}
        for link in page.links:
            u=urlsplit(link);parts=[p for p in u.path.strip('/').split('/') if p]
            if u.scheme=='https' and u.netloc==host and len(parts)==2 and parts[0] not in excluded:
                c=canonical(link)
                if c not in links:links.append(c)
        return links[:limit]


class MetalocusSourceAdapter(HTMLSourceAdapter):
    def discover(self,client,url,limit):
        final,kind,raw=client.get(url)
        if kind not in ('text/html','application/xhtml+xml'):raise ValueError('not_html')
        page=Page(final,raw.decode('utf-8','replace'));host=urlsplit(final).netloc;links=[]
        for link in page.links:
            u=urlsplit(link)
            if u.scheme=='https' and u.netloc==host and re.search(r'/en/news/[^/]+',u.path):
                c=canonical(link)
                if c not in links:links.append(c)
        return links[:limit]


class ArchinectSourceAdapter(HTMLSourceAdapter):
    def discover(self,client,url,limit):
        final,kind,raw=client.get(url)
        if kind not in ('text/html','application/xhtml+xml'):raise ValueError('not_html')
        page=Page(final,raw.decode('utf-8','replace'));host=urlsplit(final).netloc;links=[]
        for link in page.links:
            u=urlsplit(link)
            if u.scheme=='https' and u.netloc==host and re.search(r'^/firms/project/\d+/[^/]+/\d+/?$',u.path):
                c=canonical(link)
                if c not in links:links.append(c)
        return links[:limit]


class WorldArchitectureSourceAdapter(HTMLSourceAdapter):
    def discover(self,client,url,limit):
        final,kind,raw=client.get(url)
        if kind not in ('text/html','application/xhtml+xml'):raise ValueError('not_html')
        page=Page(final,raw.decode('utf-8','replace'));host=urlsplit(final).netloc;links=[]
        for link in page.links:
            u=urlsplit(link)
            if u.scheme=='https' and u.netloc==host and re.search(r'^/architecture-projects/[^/]+/[^/]+-project-pages\.html$',u.path):
                c=canonical(link)
                if c not in links:links.append(c)
        return links[:limit]


class SasakiSourceAdapter(HTMLSourceAdapter):
    def discover(self,client,url,limit):
        final,kind,raw=client.get(url)
        if kind not in ('text/html','application/xhtml+xml'):raise ValueError('not_html')
        page=Page(final,raw.decode('utf-8','replace'));host=urlsplit(final).netloc;links=[]
        for link in page.links:
            u=urlsplit(link)
            if u.scheme=='https' and u.netloc==host and re.match(r'^/projects/[^/]+/?$',u.path):
                c=canonical(link)
                if c not in links:links.append(c)
        return links[:limit]


SOURCE_ADAPTERS = {'generic': HTMLSourceAdapter(), 'jumaarchitects.be': JumaSourceAdapter(),
                   'www.archdaily.com': HTMLSourceAdapter(), 'www.dezeen.com': HTMLSourceAdapter(),
                   'www.e-architect.com': EArchitectSourceAdapter(), 'www.metalocus.es': MetalocusSourceAdapter(),
                   'archinect.com': ArchinectSourceAdapter(), 'worldarchitecture.org': WorldArchitectureSourceAdapter(),
                   'www.sasaki.com': SasakiSourceAdapter()}


def source_adapter(url):return SOURCE_ADAPTERS.get(urlsplit(url).hostname,SOURCE_ADAPTERS['generic'])


def public_url(url):
    u = urlsplit(url)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.port not in (None,443):
        raise ValueError('public_https_only')
    ips = {r[4][0] for r in socket.getaddrinfo(u.hostname,443,type=socket.SOCK_STREAM)}
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise ValueError('non_public_address')
    return urlunsplit((u.scheme,u.netloc,quote(u.path or '/',safe="/%:@!$&'()*+,;=-._~%"),
                       quote(u.query,safe="=&;%:@!$'()*+,-._~/?"),''))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None


class PublicClient:
    MAX_REQUESTS = 1800

    def __init__(self, budget=96*1024**2):
        self.opener=urllib.request.build_opener(NoRedirect())
        self.robots={};self.bytes=0;self.budget=budget;self.requests=0;self.last={}
        self.discovery_session_id=uuid.uuid4().hex

    def raw(self,url,limit):
        for _ in range(4):
            url=public_url(url)
            host=urlsplit(url).netloc
            delay=.3-(time.monotonic()-self.last.get(host,0))
            if delay>0:time.sleep(delay)
            if self.requests>=self.MAX_REQUESTS:raise ValueError('request_budget_exhausted')
            self.requests+=1;self.last[host]=time.monotonic()
            try:
                response=self.opener.open(urllib.request.Request(url,headers={'User-Agent':AGENT,'Accept-Encoding':'identity'}),timeout=12)
            except urllib.error.HTTPError as e:
                if e.code in (301,302,303,307,308):
                    redirected=urljoin(url,e.headers.get('Location',''))
                    if urlsplit(redirected).netloc!=host:raise ValueError('cross_origin_redirect')
                    robot=self.robots.get('https://'+host)
                    if robot and not robot.can_fetch(AGENT,redirected):raise ValueError('robots_disallow_redirect')
                    url=redirected;continue
                raise
            with response:
                size=min(limit,self.budget-self.bytes)
                if size<=0:raise ValueError('download_budget_exhausted')
                data=response.read(size+1);self.bytes+=len(data)
                if len(data)>size:raise ValueError('download_size_exceeded')
                return url,response.headers.get_content_type(),data
        raise ValueError('too_many_redirects')

    def get(self,url,limit=2_000_000):
        url=public_url(url);u=urlsplit(url);origin=f'{u.scheme}://{u.netloc}'
        if origin not in self.robots:
            robot=urllib.robotparser.RobotFileParser()
            try:
                _,_,data=self.raw(origin+'/robots.txt',200_000)
                robot.parse(data.decode('utf-8','replace').splitlines())
            except urllib.error.HTTPError as e:
                if e.code!=404:raise ValueError('robots_unavailable') from None
                robot.parse([])
            self.robots[origin]=robot
        if not self.robots[origin].can_fetch(AGENT,url):raise ValueError('robots_disallow')
        # Redirect targets must independently pass robots and public-address checks.
        return self.raw_checked(url,limit)

    def raw_checked(self,url,limit):
        # raw() validates every redirect address; refuse cross-origin redirects for this collector.
        final,kind,data=self.raw(url,limit)
        if urlsplit(final).netloc!=urlsplit(url).netloc:
            raise ValueError('cross_origin_redirect_requires_direct_source')
        if not self.robots[f'https://{urlsplit(url).netloc}'].can_fetch(AGENT,final):
            raise ValueError('robots_disallow_redirect')
        return final,kind,data


class Page(HTMLParser):
    def __init__(self,url,html):
        super().__init__(convert_charrefs=True)
        self.url=url;self.links=[];self.images=[];self.title=[];self.h1=[];self.capture=None;self.text=[];self.next_pages=[]
        self.feed(html)
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in ('title','h1'):self.capture=tag
        if tag=='a' and a.get('href'):
            link=urljoin(self.url,a['href']);self.links.append(link)
            if a.get('rel') and 'next' in a.get('rel','').lower():self.next_pages.append(link)
            if re.search(r'\.(jpg|jpeg|png|webp)$',urlsplit(link).path,re.I):self.images.append(link)
        if tag in ('img','source'):
            for k in ('src','data-src','data-original','data-lazy-src'):
                if a.get(k):self.images.append(urljoin(self.url,a[k]))
            for k in ('srcset','data-srcset'):
                for part in a.get(k,'').split(','):
                    if part.strip():self.images.append(urljoin(self.url,part.strip().split()[0]))
        if tag=='meta' and a.get('property')=='og:image' and a.get('content'):
            self.images.append(urljoin(self.url,a['content']))
    def handle_endtag(self,tag):
        if tag==self.capture:self.capture=None
    def handle_data(self,data):
        self.text.append(data)
        if self.capture=='title':self.title.append(data)
        elif self.capture=='h1':self.h1.append(data)
    @property
    def label(self):return re.sub(r'\s+',' ',' '.join(self.h1 or self.title)).strip()[:160]


def canonical(url):
    u=urlsplit(url);return urlunsplit((u.scheme,u.netloc,u.path.rstrip('/'),'',''))


GENERIC_INDEX_NAMES={'project','projects','work','works','architecture','architectures','portfolio','portfolios','all','index','archive'}

def _project_link(link,host):
    u=urlsplit(link);parts=[p for p in u.path.lower().split('/') if p]
    if u.scheme!='https' or u.netloc!=host or not parts or '/filter/' in u.path:return False
    if re.search(r'/20\d\d/\d\d/(?:\d\d/)?[^/]+/?$',u.path):return True
    markers={'project','projects','work','works','architecture','portfolio','buildings','building'}
    for marker in markers:
        if marker in parts:
            tail=parts[parts.index(marker)+1:]
            if tail and tail[-1] not in GENERIC_INDEX_NAMES and not tail[-1].isdigit():return True
    return bool(re.search(r'/\d{6,}/',u.path))

def _index_link(link,host):
    u=urlsplit(link);path=u.path.lower()
    if u.scheme!='https' or u.netloc!=host:return False
    return bool(re.search(r'/(?:projects?|works?|architecture|portfolio|category|page)(?:/|$)',path) or
                re.search(r'(?:^|[?&])(?:page|paged)=\d+',u.query))

def discover(client,url,limit,pages=4,index_queue=None,index_visited=None):
    """Bounded same-origin crawl; unfinished pagination resumes next batch."""
    page_limit=max(1,int(pages));queue=list(index_queue or ([url] if not index_visited else []))
    visited=set(index_visited or ());projects=[];host=urlsplit(url).netloc;queue_limit=page_limit*3;scanned=0
    while queue and scanned<page_limit and len(projects)<limit:
        current=queue.pop(0);key=urlunsplit((*urlsplit(current)[:3],urlsplit(current).query,''))
        if key in visited:continue
        visited.add(key);scanned+=1
        final,kind,raw=client.get(current)
        if kind not in ('text/html','application/xhtml+xml'):continue
        page=Page(final,raw.decode('utf-8','replace'))
        for link in page.links:
            if _project_link(link,host):
                c=canonical(link)
                if c not in projects:projects.append(c)
            elif _index_link(link,host) and link not in queue and len(queue)<queue_limit:
                queue.append(link)
        for link in page.next_pages:
            if urlsplit(link).netloc==host and link not in visited and link not in queue and len(queue)<queue_limit:
                queue.append(link)
        if not projects and page.images and current==url:projects.append(canonical(final))
    if index_queue is not None:index_queue[:]=queue
    if index_visited is not None:index_visited[:]=sorted(visited)
    return projects[:limit]


def safe_discovery_reason(exc):
    if isinstance(exc,urllib.error.HTTPError):return f'http_{exc.code}'
    if isinstance(exc,urllib.error.URLError):return f'url_error_{type(exc.reason).__name__.lower()}'
    message=' '.join(str(exc).split())
    if re.fullmatch(r'[A-Za-z0-9_ -]{1,100}',message):return message
    return type(exc).__name__


def ingest(app,client,url,config):
    if app.environment not in ('mock','production'):raise ValueError('public_collection_environment_unsupported')
    source=canonical(url)
    restriction_record=(app.setting('source_restrictions') or {}).get(source)
    if restriction_record:return {'status':'restricted_source','source':source,'reason':restriction_record.get('reason','source_restricted')}
    final,kind,raw=client.get(url)
    if kind not in ('text/html','application/xhtml+xml'):raise ValueError('not_html')
    page=source_adapter(final).parse(final,raw.decode('utf-8','replace'))
    restriction=RESTRICTIONS.search(' '.join(page.text))
    if restriction:
        restrict_source(app,source,'explicit_prohibition',restriction.group(0))
        return {'status':'restricted_source','source':source,'reason':'explicit_prohibition'}
    for row in app.rows('projects'):
        if canonical(row['data'].get('source',''))==source and row['data'].get('public_collection') and not config.get('replenish'):
            return {'status':'duplicate_project','project_id':row['id']}
    if not page.label:raise ValueError('missing_page_title')
    pid='web-'+hashlib.sha256(source.encode()).hexdigest()[:12]
    # Existing research such as Villa DR keeps its facts and identity.
    existing=next((p for p in app.rows('projects') if canonical(p['data'].get('source',''))==source),None)
    if existing:pid=existing['id']
    if config.get('replenish') and existing and len(set(page.images))<9:
        from image_policy import assess
        known=assess(app,[a for a in app.rows('assets') if a['project_id']==pid],pid)
        if known['effective_count']>=len(set(page.images)):
            return {'status':'insufficient_project_complete_known_views','project_id':pid,'source':source,
                    'discovered_images':len(set(page.images)),'reason':'existing_effective_images_cover_all_discovered_views'}
    if config.get('replenish') and not existing and len(set(page.images))<9:
        return {'status':'rejected_page_image_count','source':source,'discovered_images':len(set(page.images)),
                'candidate_state':'rejected_insufficient_images','reason':'fewer_than_9_project_images'}
    known_urls={canonical(a['data'].get('source_url','')) for a in app.rows('assets') if (app.root/a['data'].get('path','')).is_file()}
    candidates=[];download_errors=[];asset_rejections={};seen=set();old={a['data']['sha256'] for a in app.rows('assets')}
    failed_image_hosts={};blocked_image_hosts=set()
    for image_url in dict.fromkeys(page.images):
        if len(candidates)>=min(12,config['images_per_project']):break
        if urlsplit(image_url).scheme!='https':continue
        image_host=urlsplit(image_url).netloc
        if image_host in blocked_image_hosts:continue
        if canonical(image_url) in known_urls:continue
        try:
            image_final,mime,data=client.get(image_url,12_000_000)
            if mime not in ('image/jpeg','image/png','image/webp'):
                asset_rejections['unsupported_media_type']=asset_rejections.get('unsupported_media_type',0)+1;continue
            sha=hashlib.sha256(data).hexdigest()
            if sha in seen or sha in old:
                asset_rejections['duplicate_bytes']=asset_rejections.get('duplicate_bytes',0)+1;continue
            with Image.open(io.BytesIO(data)) as im:
                w,h=im.size
                if max(w,h)<config['min_long_edge'] or min(w,h)<600:
                    asset_rejections['low_resolution']=asset_rejections.get('low_resolution',0)+1;continue
                if w*h>40_000_000:
                    asset_rejections['image_pixel_limit']=asset_rejections.get('image_pixel_limit',0)+1;continue
                im.verify()
            seen.add(sha)
            candidates.append((w*h,w,h,sha,image_final,data,mime))
        except Exception as exc:
            reason=safe_discovery_reason(exc)
            download_errors.append({'url':image_url,'reason':reason})
            # Repeated deterministic failures from one CDN must not consume the
            # entire batch. This does not bypass robots or redirects; it stops
            # that image host and lets the scheduler try another source.
            stable=('robots_unavailable','robots_disallow','cross_origin_redirect','public_https_only')
            if any(code in reason for code in stable):
                failed_image_hosts[image_host]=failed_image_hosts.get(image_host,0)+1
                if failed_image_hosts[image_host]>=2:blocked_image_hosts.add(image_host)
            if 'budget_exhausted' in reason:break
            continue
    candidates.sort(reverse=True,key=lambda x:x[0])
    assets=[];fingerprints=[a['data']['dhash'] for a in app.rows('assets') if a['project_id']==pid and a['data'].get('dhash')]
    for _,w,h,sha,image_url,data,mime in candidates:
        ext={'image/jpeg':'.jpg','image/png':'.png','image/webp':'.webp'}[mime]
        path=app.root/'media'/(sha+ext);path.parent.mkdir(exist_ok=True);path.write_bytes(data)
        ph=dhash(path)
        if any((int(ph,16)^int(other,16)).bit_count()<=3 for other in fingerprints):
            path.unlink();asset_rejections['near_duplicate_or_crop']=asset_rejections.get('near_duplicate_or_crop',0)+1;continue
        fingerprints.append(ph)
        assets.append({'id':pid+'-'+sha[:12],'project_id':pid,'data':{'path':path.relative_to(app.root).as_posix(),
            'sha256':sha,'dhash':ph,'pixels':[w,h],'source_url':image_url,'source_page':source,
            'downloaded_at':utcnow(),'public_status':'public_source','origin':'public_web',
            'rights_status':'not_assessed','ai_processing_allowed':False,'test_processing_allowed':True,
            'asset_type':'public_web_image_unclassified','order':len(assets),'quality_score':min(95,60+w*h/200000),
            'original_bytes_preserved':True,'used':False}})
        if len(assets)>=config['images_per_project']:break
    if not assets:return {'status':'no_new_hd_images','project_id':pid,'source':source,'reason':'no_new_usable_images',
                          'asset_rejections':asset_rejections,'download_errors':download_errors}
    fid=pid+':source_page_title'
    text='公开来源页面标题：'+page.label+'。'
    project=existing['data'] if existing else {'name':page.label,'topic':'建筑作品研究','topic_family':'公开建筑作品',
        'title':'建筑作品 X 空间阅读','risk':'low','editorial_score':70,
        'observations':[{'fact_id':fid,'text':text}], 'template':None,
        'attribution':'MOCK 测试稿｜公开建筑图片研究资料，实景/效果图类别待核验；非公司业绩展示。来源：'+source,
        'source':source}
    if not existing:project['title']='建筑作品'+pid[-4:]+' X 空间阅读'
    page_text=' '.join(page.text)
    medium='photography' if re.search(r'Pictures\s*©|Photography\s*[:©]',page_text,re.I) else ('rendering' if re.search(r'visuali[sz]ation|spectrum|rendering',page_text,re.I) else 'unverified')
    if not existing and medium!='unverified':
        project['medium']=medium
        label='实景摄影' if medium=='photography' else '建筑效果图'
        project['attribution']='MOCK 内部研究｜'+label+'；第三方项目，非美华建设业绩。来源：'+source
    project.update(public_collection=True,public_collection_at=utcnow(),test_only=(app.environment=='mock'),company_participation=False)
    # New image selection gets a new revision; prior approvals cannot apply to it.
    if existing and project.get('template'):
        for draft in project['template'].values():
            combined=[a for a in app.rows('assets') if a['project_id']==pid]+assets
            from image_policy import assess
            selected=assess(app,combined,pid)['accepted_ids'][:14]
            draft.update(asset_ids=selected,cover_asset=selected[0] if selected else None,generation_mode='mock_public_asset_composition')
            if 'MOCK' not in draft['attribution']:draft['attribution']='MOCK 内部测试研究｜'+draft['attribution']
    with app.db:
        app.db.execute('INSERT INTO projects VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data',(pid,dump(project)))
        if not existing:
            app.db.execute('INSERT OR REPLACE INTO facts VALUES(?,?,?)',(fid,pid,dump({'value':text,'verified':True,
                'source':source,'evidence_type':'page_title_only','observed_at':utcnow()})))
        for a in assets:app.db.execute('INSERT OR IGNORE INTO assets VALUES(?,?,?)',(a['id'],pid,dump(a['data'])))
        app.event('public_assets_collected',{'project_id':pid,'images':len(assets),'mode':'mock_only','source':source})
    return {'status':'imported','project_id':pid,'source':source,'images':len(assets),'pixels':[a['data']['pixels'] for a in assets],
            'asset_rejections':asset_rejections,'download_errors':download_errors,'existing_project':bool(existing)}


def collect(app,client=None,force=False,production_memory=None):
    if app.environment not in ('mock','production'):raise ValueError('public_collection_environment_unsupported')
    config=DEFAULT|app.config.get('public_collection',{})
    config['images_per_project']=max(16,config['images_per_project'])
    config['pages_per_source']=max(1,config['pages_per_source'])
    config['replenish']=True
    if not config['enabled']:return {'status':'disabled'}
    client=client or PublicClient(min(96,config['daily_download_mb'])*1024**2)
    checkpoint=json.loads(checkpoint_path(app).read_text(encoding='utf-8')) if checkpoint_path(app).exists() else {'processed':[],'pending':{},'batches':0}
    session=getattr(client,'discovery_session_id','single-collect')
    if checkpoint.get('pagination_session')!=session:
        checkpoint.update(pagination_session=session,index_pending={},index_visited={},index_done=[])
    processed=set(checkpoint.get('processed',[]))
    _requeue_missing_active_media(app,processed,{urlsplit(s).netloc for s in active_source_urls()})
    pending={host:list(dict.fromkeys(urls)) for host,urls in checkpoint.get('pending',{}).items()}
    sources=list(config['sources'])
    if production_memory:
        sources.sort(key=lambda s:production_memory['source_preferences'].get((urlsplit(s).hostname or '').removeprefix('www.'),0),reverse=True)
    # Resume at the saved source cursor; pending project URLs survive batches.
    cursor=checkpoint.get('source_cursor')
    if cursor:
        start=next((i for i,source in enumerate(sources) if urlsplit(source).netloc==cursor),0)
        sources=sources[start:]+sources[:start]
    results=[];imported=0;discovered=0;source_stats={};index_pages_scanned=0;new_candidate_urls=0
    inventory=sum(bool(p['data'].get('public_collection')) for p in app.rows('projects'))
    max_inventory=min(120,max(1,int(config.get('max_inventory_projects',30))))
    if inventory>=max_inventory:return {'status':'inventory_limit'}
    # Refresh only short queues so repeated index scans do not consume the
    # request budget needed to fetch candidate galleries.
    for source in sources:
        host=urlsplit(source).netloc
        stat=source_stats.setdefault(host,{'discovered':0,'attempted':0,'qualified':0,'skipped':0})
        queue=pending.setdefault(host,[])
        queue[:]=[url for url in queue if url not in processed]
        if len(queue)>=2 or host in checkpoint.get('index_done',[]):continue
        try:
            adapter=source_adapter(source);index_queue=checkpoint.setdefault('index_pending',{}).setdefault(host,[])
            index_visited=checkpoint.setdefault('index_visited',{}).setdefault(host,[]);before_pages=len(index_visited)
            limit=max(12,config['pages_per_source']*3)
            if type(adapter).discover is HTMLSourceAdapter.discover:
                found=adapter.discover(client,source,limit,config['pages_per_source'],index_queue,index_visited)
            else:found=adapter.discover(client,source,limit)
            index_pages_scanned+=max(0,len(index_visited)-before_pages)
            stat['index_pages_scanned']=stat.get('index_pages_scanned',0)+max(0,len(index_visited)-before_pages)
            stat['discovered']+=len(found);discovered+=len(found)
            additions=[canonical(url) for url in found if canonical(url) not in processed and canonical(url) not in queue]
            new_candidate_urls+=len(additions);queue.extend(additions)
            if not index_queue:checkpoint.setdefault('index_done',[]).append(host)
        except Exception as e:
            stat['skipped']+=1;results.append({'source':source,'stage':'index_discovery','status':'skipped','reason':safe_discovery_reason(e)})
    # Attempt candidates round-robin across sources. A maximum of two from one
    # source per batch preserves diversity while the durable pending queues let
    # later batches continue without rediscovery or duplicate downloads.
    terminal={'restricted_source','duplicate_project','insufficient_project_complete_known_views',
              'rejected_page_image_count','no_new_hd_images','imported'}
    exhausted=False;last_attempted_host=None
    for round_index in range(2):
        for source in sources:
            host=urlsplit(source).netloc;stat=source_stats[host];queue=pending.setdefault(host,[])
            while queue and queue[0] in processed:queue.pop(0)
            if not queue:continue
            if imported>=min(4,config['projects_per_run']):break
            url=queue[0]
            try:
                last_attempted_host=host
                stat['attempted']+=1
                result=ingest(app,client,url,config);results.append(result)
                if result.get('status') in terminal:
                    processed.add(url);queue.pop(0)
                if result.get('project_id'):
                    from image_policy import assess
                    check=assess(app,[a for a in app.rows('assets') if a['project_id']==result['project_id']],result['project_id'])
                    result['image_check']=check
                    result['candidate_state']='pending_semantic_review' if check['effective_count']>=9 else 'rejected_insufficient_images'
                    stat['qualified']+=int(check['effective_count']>=9)
                    imported+=int(check['effective_count']>=9)
                    if check['effective_count']<9 and result.get('status')=='imported':
                        if result.get('existing_project'):_discard_project_assets(app,result['project_id'])
                        else:_discard_incomplete_project(app,result['project_id'])
                        result['discarded_after_gate']=True
            except Exception as e:
                reason=safe_discovery_reason(e)
                stat['skipped']+=1;results.append({'source':url,'stage':'project_ingest','status':'skipped','reason':reason})
                # Keep this candidate queued, but let the next source use the
                # budget first so a large gallery cannot starve the rest.
                if 'budget_exhausted' in reason:
                    ordered=[urlsplit(s).netloc for s in sources]
                    checkpoint['source_cursor']=ordered[(ordered.index(host)+1)%len(ordered)]
                    exhausted=True;break
                # Access/format failures are terminal for this exact URL; later
                # project links from the same source remain eligible.
                processed.add(url);queue.pop(0)
        if exhausted or imported>=min(4,config['projects_per_run']):break
    if not exhausted:
        if last_attempted_host:
            ordered=[urlsplit(source).netloc for source in sources]
            checkpoint['source_cursor']=ordered[(ordered.index(last_attempted_host)+1)%len(ordered)]
    checkpoint['processed']=sorted(processed)
    checkpoint['pending']={host:urls for host,urls in pending.items() if urls}
    checkpoint['batches']=int(checkpoint.get('batches',0))+1
    checkpoint['last_batch_at']=utcnow(); checkpoint['last_results']=len(results)
    checkpoint_path(app).write_text(json.dumps(checkpoint,ensure_ascii=False,indent=2),encoding='utf-8')
    report={'status':'completed','environment':app.environment,'results':results,'network_bytes':client.bytes,'real_publication_allowed':False,
            'inventory':inventory_status(app),'batch':checkpoint['batches'],'discovered_projects':discovered,
            'new_candidate_urls':new_candidate_urls,'source_pages_scanned':index_pages_scanned,
            'source_pages_pending':sum(len(urls) for urls in checkpoint.get('index_pending',{}).values()),
            'new_candidates_attempted':sum(s['attempted'] for s in source_stats.values()),'source_stats':source_stats}
    (app.root/'public_collection_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    with app.db:app.event('public_collection_cycle',report)
    return report


if __name__=='__main__':
    from pipeline import Runtime
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args()
    app=Runtime(a.root)
    try:print(json.dumps(collect(app),ensure_ascii=False))
    finally:app.close()
