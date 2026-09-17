"""Generate explicit mock diagrams; never label third-party assets as licensed."""
import copy
import hashlib
import json
import random
import shutil
from pathlib import Path
from PIL import Image,ImageDraw
from content_os import ROOT
from pipeline import Runtime,DEFAULT


def dhash(path):
    with Image.open(path) as im:
        im=im.convert('L').resize((9,8))
        pixels=[im.getpixel((x,y)) for y in range(8) for x in range(9)]
        bits=0
        for y in range(8):
            for x in range(8):bits=(bits<<1)|int(pixels[y*9+x]>pixels[y*9+x+1])
    return f'{bits:016x}'


def generated_fixture(path,label,seed_value):
    """Create deterministic mock media when ignored local samples are absent."""
    rng=random.Random(seed_value)
    im=Image.new('RGB',(1600,1000),(242,237,225));draw=ImageDraw.Draw(im)
    for _ in range(65):
        x,y=rng.randrange(1500),rng.randrange(900)
        draw.rectangle((x,y,min(1599,x+rng.randrange(60,400)),min(999,y+rng.randrange(60,300))),fill=tuple(rng.randrange(40,220) for _ in range(3)))
    draw.rectangle((0,0,1599,26),fill=(255,255,255));draw.text((8,8),f'MOCK ONLY / GENERATED TEST {label}',fill=(0,0,0))
    path.parent.mkdir(parents=True,exist_ok=True);im.save(path)


def init_mock(target,base=ROOT,count=14):
    target=Path(target);base=Path(base)
    if (target/'content.sqlite').exists():
        app=Runtime(target)
        if app.environment!='mock':app.close();raise ValueError('不能将真实库改成模拟库')
        if not app.setting('initialized'):app.close();raise ValueError('模拟库初始化不完整，须人工检查后恢复')
        return app
    target.mkdir(parents=True,exist_ok=True)
    (target/'media').mkdir(exist_ok=True)
    if (base/'rules').exists():shutil.copytree(base/'rules',target/'rules',dirs_exist_ok=True)
    seed=json.loads((base/'seed.json').read_text(encoding='utf-8'))
    seed['settings']['environment']='mock'
    for p,a in seed['accounts'].items():
        a['handle']='MOCK-MeihuaJianshe-'+p
        a['note']='模拟身份，不对应真实授权'
        a['scopes']=[]
    for a in seed['assets']:
        source=base/a['data']['path'];destination=target/a['data']['path']
        if source.is_file():shutil.copyfile(source,destination)
        else:
            generated_fixture(destination,a['id'],int(hashlib.sha256(a['id'].encode()).hexdigest()[:16],16))
            a['data'].update({'sha256':hashlib.sha256(destination.read_bytes()).hexdigest(),'dhash':dhash(destination),'pixels':[1600,1000],'origin':'generated_test_fixture','rights_status':'simulation_only','asset_type':'mock_diagram'})
    for i in range(count):
        pid=f'mock-{i+1:02}'
        if any(p['id']==pid for p in seed['projects']):
            existing=[a for a in seed['assets'] if a['project_id']==pid]
            if not existing or any(a['data'].get('origin')!='generated_test_fixture' for a in existing):
                raise ValueError('模拟项目ID与非测试素材冲突')
            continue
        ids=[]
        for n in range(9):
            aid=f'{pid}-{n+1:02}';ids.append(aid)
            path=target/'media'/f'{aid}.png';generated_fixture(path,f'{i+1:02}-{n+1}',i*100+n)
            seed['assets'].append({'id':aid,'project_id':pid,'data':{'path':f'media/{aid}.png','sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'dhash':dhash(path),'pixels':[1600,1000],'source_url':f'mock://generated/{aid}','public_status':'public_source','origin':'generated_test_fixture','rights_status':'simulation_only','asset_type':'mock_diagram','order':n,'quality_score':50,'used':False}})
        family='空间序列' if i%2==0 else '色块构成'
        obs=[{'fact_id':pid+':o1','text':'测试图由矩形色块构成，用于验证图片顺序与文案匹配。'}, {'fact_id':pid+':o2','text':'画面标注 MOCK ONLY，不代表真实建筑项目或商业案例。'}]
        for o in obs:seed['facts'].append({'id':o['fact_id'],'project_id':pid,'data':{'value':o['text'],'verified':True,'source':f'mock://generated/{pid}','evidence_type':'generated_test_fixture','asset_ids':ids}})
        seed['projects'].append({'id':pid,'data':{'name':'模拟项目 '+str(i+1),'topic':family,'topic_family':family,'title':f'测试体块{i+1:02} X 庭院留白','source':f'mock://generated/{pid}','attribution':'MOCK ONLY｜程序生成测试示意效果图，不代表真实项目，不可发布到真实账号。','observations':obs,'template':None,'risk':'low','cover_type':'overall' if i%3 else 'detail','editorial_score':80-i/100}})
        seed['licenses'].append({'id':pid+':simulation','project_id':pid,'data':{'status':'simulation_only','note':'程序绘制的测试图；没有创建第三方授权','platforms':[],'asset_ids':ids}})
    (target/'seed.json').write_text(json.dumps(seed,ensure_ascii=False,indent=2),encoding='utf-8')
    (target/'config.json').write_text(json.dumps(DEFAULT|{'autonomy':'low_risk_mock'},indent=2),encoding='utf-8')
    app=Runtime(target)
    try:
        app.seed(target/'seed.json');app.environment='mock'
    except Exception:
        app.close()
        raise
    return app


def index_assets(app):
    count=0
    with app.db:
        for a in app.rows('assets'):
            p=app.root/a['data']['path']
            if p.exists() and not a['data'].get('dhash'):
                a['data']['dhash']=dhash(p)
                app.db.execute('UPDATE assets SET data=? WHERE id=?',(json.dumps(a['data'],ensure_ascii=False,sort_keys=True,separators=(',',':')),a['id']));count+=1
        if count:app.event('perceptual_index',{'count':count})
    return count
