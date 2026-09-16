"""Small loopback-only action page. No secrets, database download or external callbacks."""
import argparse
import html
import json
import secrets
from pathlib import Path
from http.server import HTTPServer,BaseHTTPRequestHandler
from urllib.parse import parse_qs,urlparse
from datetime import datetime,timezone
from content_os import ROOT,utcnow
from pipeline import Runtime
from fixtures import init_mock
from runner import tick


def make_server(root=ROOT,port=8766):
    token=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def valid_host(self):return self.headers.get('Host')==f'127.0.0.1:{self.server.server_port}'
        def send(self,status,body,kind='text/html; charset=utf-8'):
            self.send_response(status);self.send_header('Content-Type',kind)
            self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers();self.wfile.write(body.encode('utf-8'))
        def form(self,action,label,env,extra=''):
            return f'<form method="post" action="/action"><input type="hidden" name="token" value="{token}"><input type="hidden" name="env" value="{env}"><input type="hidden" name="action" value="{action}">{extra}<button>{html.escape(label)}</button></form>'
        def do_GET(self):
            if not self.valid_host():return self.send(403,'Host rejected')
            url=urlparse(self.path)
            if url.path=='/health':
                return self.send(200,json.dumps({'app':'meihua-content-os','status':'ok'}),'application/json')
            if url.path=='/asset':
                q=parse_qs(url.query);env=q.get('env',['production'])[0];aid=q.get('id',[''])[0]
                if env not in ('production','mock'):return self.send(400,'Invalid environment')
                app=init_mock(root/'sandbox') if env=='mock' else Runtime(root)
                try:
                    a=next((x for x in app.rows('assets') if x['id']==aid),None)
                    if not a:return self.send(404,'Unknown asset')
                    path=(app.root/a['data']['path']).resolve()
                    if not path.is_relative_to((app.root/'media').resolve()) or path.suffix not in ('.jpg','.png'):return self.send(403,'Invalid asset')
                    self.send_response(200);self.send_header('Content-Type','image/png' if path.suffix=='.png' else 'image/jpeg');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(path.read_bytes());return
                finally:app.close()
            if urlparse(self.path).path not in ('/','/mock'):return self.send(404,'Not found')
            mock=urlparse(self.path).path=='/mock';env='mock' if mock else 'production'
            app=init_mock(root/'sandbox') if mock else Runtime(root)
            try:
                app.dashboard()
                page=(app.root/'今日待处理.html').read_text(encoding='utf-8')
                page=page.replace('<p><a href="README.md">使用说明</a> · <a href="analytics_report.json">复盘记录</a> · <a href="status.json">系统状态</a></p>','')
                controls='<p><a href="/">真实资料库</a> · <a href="/mock">Mock 测试环境</a></p>'
                controls+=self.form('tick','更新本环境',env)+self.form('pause','暂停本环境',env)+self.form('resume','恢复本地运行',env)
                controls+='<p>按钮仅作用于当前环境；没有真实发布连接。Mock 的低风险自动确认只用于测试图。</p>'
                pending=[]
                for c in app.db.execute('SELECT id FROM contents').fetchall():
                    for p in ('douyin','xiaohongshu'):
                        if app.review(c['id'],p,False)['status']=='needs_approval':
                            extra=f'<input type="hidden" name="cid" value="{html.escape(c["id"],quote=True)}"><input type="hidden" name="platform" value="{p}">'
                            pending.append(self.form('approve','确认 '+c['id']+' / '+p,env,extra))
                notices=[]
                for n in app.db.execute('SELECT id,message FROM notices WHERE ack_at IS NULL LIMIT 20'):
                    notices.append(self.form('ack','已处理：'+n['message'],env,f'<input type="hidden" name="notice_id" value="{n["id"]}">'))
                controls+='<h2>待确认</h2>'+(''.join(pending) or '<p>暂无通过硬性检查的待确认内容。</p>')
                controls+='<h2>内容预览</h2>'
                for c in app.db.execute('SELECT id FROM contents ORDER BY id LIMIT 6').fetchall():
                    for platform in ('douyin','xiaohongshu'):
                        d=app.latest(c['id'],platform)['data']
                        controls+='<details><summary>'+html.escape(d['title']+' / '+platform)+'</summary><pre>'+html.escape(d['body']+'\n\n'+d['attribution']+'\n'+' '.join('#'+x for x in d['hashtags']))+'</pre><div class="pictures">'
                        controls+=''.join('<img alt="顺序 '+str(i+1)+'" src="/asset?env='+env+'&amp;id='+html.escape(aid,quote=True)+'">' for i,aid in enumerate(d['asset_ids']))
                        controls+='</div></details>'
                controls+='<h2>异常处理</h2>'+''.join(notices)
                ai_status=app.root/'ai_runtime_status.json'
                if ai_status.exists():
                    controls+='<details open><summary>Production 主系统 / 隔离 Mock AI 测试</summary><pre>'+html.escape(ai_status.read_text(encoding='utf-8'))+'</pre><p>测试稿件、模拟发布与数据仅在 ai_test 中；不计入真实发布。</p></details>'
                if app.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_decisions'").fetchone():
                    controls+='<h2>AI 决策与用量</h2>'
                    for run in app.db.execute('SELECT key,state,error_code FROM ai_runs ORDER BY at DESC LIMIT 6'):
                        controls+='<p>'+html.escape(run['key']+'：'+run['state']+' '+(run['error_code'] or ''))+'</p>'
                    for decision in app.db.execute('SELECT at,task,result FROM ai_decisions ORDER BY at DESC LIMIT 6'):
                        controls+='<details><summary>'+html.escape(decision['at']+' / '+decision['task'])+'</summary><pre>'+html.escape(json.dumps(json.loads(decision['result']),ensure_ascii=False,indent=2))+'</pre></details>'
                    from model_adapter import usage
                    controls+='<details><summary>每日 / 每周用量与预算</summary><pre>'+html.escape(json.dumps(usage(app,datetime.now(timezone.utc)),ensure_ascii=False,indent=2))+'</pre></details>'
                report=app.root/'analytics_report.json'
                if report.exists():
                    controls+='<details><summary>复盘结果（当前环境）</summary><pre>'+html.escape(report.read_text(encoding='utf-8'))+'</pre></details>'
                page=page.replace('</aside>','</aside>'+controls,1)
                page=page.replace('</style>','form{display:inline-block;margin:4px}button{padding:9px 16px;cursor:pointer;border:1px solid #73907d;border-radius:5px;background:#fff;color:#254c3b}pre{white-space:pre-wrap}.pictures{display:flex;gap:8px;flex-wrap:wrap}.pictures img{max-width:250px;object-fit:contain}details{margin:12px 0;padding:10px;background:white}</style>')
                self.send(200,page)
            finally:app.close()
        def do_POST(self):
            expected=f'http://127.0.0.1:{self.server.server_port}'
            if not self.valid_host() or self.headers.get('Origin')!=expected or self.path!='/action':return self.send(403,'Origin rejected')
            try:length=int(self.headers.get('Content-Length','0'))
            except ValueError:return self.send(400,'Invalid length')
            if length<1 or length>8192:return self.send(413,'Invalid size')
            values=parse_qs(self.rfile.read(length).decode('utf-8'))
            def value(k):return values.get(k,[''])[0]
            if not secrets.compare_digest(value('token'),token):return self.send(403,'CSRF rejected')
            env=value('env')
            if env not in ('mock','production'):return self.send(400,'Invalid environment')
            app=init_mock(root/'sandbox') if env=='mock' else Runtime(root)
            try:
                action=value('action')
                if action=='tick':tick(app)
                elif action in ('pause','resume'):app.pause(action=='pause')
                elif action=='approve':app.approve(value('cid'),value('platform'),'LOCAL_OPERATOR')
                elif action=='ack':
                    with app.db:
                        app.db.execute('UPDATE notices SET ack_at=? WHERE id=?',(utcnow(),int(value('notice_id'))))
                        app.event('notice_acknowledged',{'id':int(value('notice_id')),'actor':'LOCAL_OPERATOR'})
                else:return self.send(400,'Unknown action')
                self.send_response(303);self.send_header('Location','/mock' if env=='mock' else '/');self.end_headers()
            except Exception as e:self.send(409,'操作未执行：'+html.escape(str(e)))
            finally:app.close()
        def log_message(self,*args):pass
    return HTTPServer(('127.0.0.1',port),Handler)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--port',type=int,default=8766);p.add_argument('--root',type=Path,default=ROOT);args=p.parse_args()
    s=make_server(root=args.root,port=args.port)
    print(f'今日待处理：http://127.0.0.1:{s.server_port}',flush=True)
    try:s.serve_forever()
    except KeyboardInterrupt:pass
    finally:s.server_close()
