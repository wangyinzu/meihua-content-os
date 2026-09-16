"""Nine-image hard gate. Originals are read only; hashes bind all checks."""
import hashlib
from functools import lru_cache
from pathlib import Path
from PIL import Image,ImageOps,ImageStat,ImageFilter

MIN_IMAGES=9
RULE_VERSION='bible-20260916-nine-images-v2'
POLICY={'minimum_effective_images':9,'minimum_long_edge':1600,'minimum_short_edge':900,
        'no_duplicate_or_crop_padding':True,'independent_platform_cover_and_order':True,
        'default_coverage':['cover','overall','core_space_or_primary_view','detail_or_material','supplementary_view'],
        'coverage_adjustable_with_project_reason':True,'insufficient_assets':'supplement_then_next_project',
        'semantic_review_required':True}


def hash_image(im):
    small=im.convert('L').resize((9,8));pixels=[small.getpixel((x,y)) for y in range(8) for x in range(9)];bits=0
    for y in range(8):
        for x in range(8):bits=(bits<<1)|int(pixels[y*9+x]>pixels[y*9+x+1])
    return bits


@lru_cache(maxsize=512)
def analyze(path,sha):
    with Image.open(path) as source:
        im=ImageOps.exif_transpose(source).convert('RGB');w,h=im.size
        gray=im.convert('L').resize((128,128))
        entropy=gray.entropy();contrast=ImageStat.Stat(gray).stddev[0]
        edges=ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES).crop((2,2,126,126))).mean[0]
        crops=[]
        for ratio in (.9,.75,.5):
            cw,ch=round(w*ratio),round(h*ratio)
            for x,y in ((0,0),(w-cw,0),(0,h-ch),(w-cw,h-ch),((w-cw)//2,(h-ch)//2)):
                crops.append(hash_image(im.crop((x,y,x+cw,y+ch))))
        return {'pixels':[w,h],'hash':hash_image(im),'crops':crops,'entropy':entropy,'contrast':contrast,'edges':edges,
                'quality_ok':max(w,h)>=1600 and min(w,h)>=900 and entropy>=3 and contrast>=5 and edges>=.5}


def near(a,b):
    if (a['hash']^b['hash']).bit_count()<=4:return True
    return any((a['hash']^h).bit_count()<=2 for h in b['crops']) or any((b['hash']^h).bit_count()<=2 for h in a['crops'])


def assess(app,rows,project_id=None):
    accepted=[];rejected=[];signatures=[];seen=set()
    for row in rows:
        d=row['data'];aid=row['id'];reason=None
        path=(app.root/d.get('path','')).resolve()
        if d.get('editorial_exclusion'):reason='editorial_near_duplicate_or_relevance'
        elif project_id and row['project_id']!=project_id:reason='wrong_project'
        elif d.get('public_status')!='public_source':reason='not_public'
        elif d.get('usage_restriction') in ('explicit_prohibition','paid_license_required','takedown'):reason='restricted'
        elif not path.is_relative_to((app.root/'media').resolve()) or not path.is_file():reason='missing_image'
        else:
            sha=hashlib.sha256(path.read_bytes()).hexdigest()
            if sha!=d.get('sha256'):reason='integrity'
            elif sha in seen:reason='duplicate_bytes'
            else:
                try:sig=analyze(str(path),sha)
                except Exception:reason='invalid_image'
                else:
                    if not sig['quality_ok']:reason='low_quality'
                    elif any(near(sig,old) for old in signatures):reason='near_duplicate_or_crop'
                    else:seen.add(sha);signatures.append(sig);accepted.append(aid)
        if reason:rejected.append({'asset_id':aid,'reason':reason})
    return {'minimum':MIN_IMAGES,'effective_count':len(accepted),'accepted_ids':accepted,'rejected':rejected,
            'status':'sufficient_for_semantic_review' if len(accepted)>=MIN_IMAGES else 'insufficient_assets',
            'semantic_assurance':'requires_image_project_fact_and_near_duplicate_review'}


def migrate(app):
    from content_os import dump
    current=next(r['data'] for r in app.rows('rules') if r['version']==app.setting('active_rule'))
    if current.get('version')==RULE_VERSION:return False
    updated=dict(current,version=RULE_VERSION,image_policy=POLICY,small_coherent_sets_allowed=False)
    with app.db:
        app.db.execute('INSERT OR IGNORE INTO rules VALUES(?,?)',(RULE_VERSION,dump(updated)))
        app.db.execute('UPDATE settings SET value=? WHERE key="active_rule"',(dump(RULE_VERSION),))
        for project in app.rows('projects'):
            if not project['data'].get('template'):continue
            for platform,draft in project['data']['template'].items():draft['rule_version']=RULE_VERSION
            app.db.execute('UPDATE projects SET data=? WHERE id=?',(dump(project['data']),project['id']))
        # Preserve prior revisions and decisions; create a new rule-bound version.
        for row in app.db.execute('SELECT content_id,platform,MAX(version) FROM revisions GROUP BY content_id,platform').fetchall():
            draft=app.latest(row[0],row[1])['data'];draft['rule_version']=RULE_VERSION
            app.add_revision(row[0],row[1],draft)
        app.event('nine_image_rule_activated' ,{'old_version':current['version'],'new_version':RULE_VERSION,
            'minimum':MIN_IMAGES,'prior_approvals_invalidated_by_binding':True,'publishing_enabled':False})
    return True
