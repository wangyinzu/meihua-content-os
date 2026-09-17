"""Cloud control admission only; no scheduler, AI, publishing or persistence replacement."""
import base64,json,os,urllib.request
REPO='wangyinzu/meihua-content-os'
BRANCH='control-center-pages'
def read_control(fetch=None):
    token=os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if not token and fetch is None:raise RuntimeError('cloud_control_unavailable')
    req=urllib.request.Request(f'https://api.github.com/repos/{REPO}/contents/control-plane.json?ref={BRANCH}',headers={'Authorization':'Bearer '+(token or ''),'Accept':'application/vnd.github+json','User-Agent':'meihua-control-gate'})
    try:
        if fetch is not None:d=fetch(req)
        else:
            with urllib.request.urlopen(req,timeout=10) as r:d=json.load(r)
        c=json.loads(base64.b64decode(d['content']))
        if c.get('version')!=1 or any(type(c.get(k)) is not bool for k in ('paused','ai_enabled','publishing_disabled')) or c['publishing_disabled'] is not True:raise ValueError()
        return c
    except Exception:raise RuntimeError('cloud_control_unavailable') from None

def admit(ai=False,autonomous=False,fetch=None):
    if os.environ.get('GITHUB_ACTIONS')!='true':return
    c=read_control(fetch)
    if autonomous and not c.get('autonomous_operation',False):raise RuntimeError('cloud_autonomy_disabled')
    if c['paused']:raise RuntimeError('cloud_control_paused')
    if ai and not c['ai_enabled']:raise RuntimeError('cloud_ai_disabled')
    return c

if __name__=='__main__':admit()
