import unittest
import tempfile
import base64
import hashlib
import io
import json
import copy
from unittest.mock import patch
from pathlib import Path
from PIL import Image

from ai_decision import validate_editor
from ai_decision import review_visuals
from six_project_production import REVIEW_INSTRUCTION,durable_candidates,initialize_production_content,prepare_existing,production_candidate,produce,project_identity,retain_nine_visual_assets,review_payload,selected_visual_analysis,shared_visual_package,transfer
from fixtures import init_mock


class FakeDB:
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def execute(self,*args):return None


class FakeApp:
    def __init__(self,assets):
        self.assets=assets;self.db=FakeDB();self.root=__import__('pathlib').Path('.')
    def rows(self,table):
        if table=='projects':return [{'id':'qualified','data':{'source':'https://example.com/q'}},{'id':'short','data':{'source':'https://example.com/s'}}]
        if table=='facts':return [{'id':'f','project_id':'qualified','data':{'verified':True,'source':'https://example.com/q'}},{'id':'s','project_id':'short','data':{'verified':True,'source':'https://example.com/s'}}]
        return self.assets
    def setting(self,key):return {}
    def publish_rights_status(self,pid,platform):return {'status':'rights_pending'}


class SixProjectProductionTests(unittest.TestCase):
    def run_review_recomposition(self,responder):
        from datetime import datetime,timezone
        from types import SimpleNamespace
        ids=[f'a{i}' for i in range(9)]
        decision={'selected_project':'p','candidates':[],'rejected':[],'reason':'visible evidence','risks':[],
                  'confidence':0.8,'visual_analysis':[],'platforms':{}}
        for pl in ('douyin','xiaohongshu'):
            decision['platforms'][pl]={'title':'Light X Space','body':'A red carpet anchors the room.',
                'asset_ids':ids.copy(),'cover_asset':ids[0],'fact_ids':['f'],'platform':pl,'rule_version':'v1',
                'attribution':'source','source_url':'https://example.com/p','hashtags':['space']}
        candidate={'id':'p','assets':[{'id':f'a{i}','sha256':str(i)} for i in range(10)],'facts':[{'id':'f'}],
                   'templates':copy.deepcopy(decision['platforms'])}
        app=SimpleNamespace();captured=[];calls=[]
        class FinalDecisionCaptured(RuntimeError):pass
        def invoke(adapter,task,tier,data,now,instruction,images=None,**options):
            calls.append(task)
            if task=='visual_analysis':
                value={'assets':[{'asset_id':a['id'],'quality_ok':True,'project_relevant':True,'description':'visible room'} for a in data['assets']]}
            elif task=='editor':
                if 'current_decision' not in data:value=copy.deepcopy(decision)
                else:
                    captured.append({'data':copy.deepcopy(data),'instruction':instruction,'options':options})
                    value=responder(copy.deepcopy(data['current_decision']),len(captured))
            else:
                needs_repair='red carpet' in data['copies'][0]['body']
                value={'approved':not needs_repair,'issues':[{'category':'image_text_mismatch','message':'The floor is gray hard flooring, not a red carpet.','asset_ids':['a0']}] if needs_repair else [],
                       'reviewed_asset_ids':data['visible_asset_ids'],'confidence':0.8}
            return value,[f'call-{len(calls)}']
        with patch('six_project_production.prepare_existing'), \
             patch('six_project_production.initialize_production_content',return_value='MH-P'), \
             patch('six_project_production.decision_valid',return_value=False), \
             patch('six_project_production.context',return_value={'eligible_projects':[],'recent_copy_openings':[]}), \
             patch('six_project_production.production_candidate',return_value=candidate), \
             patch('six_project_production.ResponsesAdapter',return_value=object()), \
             patch('six_project_production.visuals',return_value=[]), \
             patch('six_project_production.resume_call',side_effect=invoke), \
             patch('six_project_production.save_decision',side_effect=FinalDecisionCaptured) as saved:
            try:produce(app,'p',datetime.now(timezone.utc),auto_approve=False)
            except FinalDecisionCaptured:pass
        return decision,captured,calls,saved

    def test_review_recomposition_receives_current_drafts_and_only_locked_nine_images(self):
        def revise(value,attempt):
            for draft in value['platforms'].values():draft['body']='Gray hard flooring anchors the room.'
            return value
        original,captured,calls,saved=self.run_review_recomposition(revise)
        self.assertEqual(len(captured),1);saved.assert_called_once()
        data=captured[0]['data'];ids=original['platforms']['douyin']['asset_ids']
        self.assertEqual(data['current_decision']['platforms'],{pl:{**draft,'image_order':ids} for pl,draft in original['platforms'].items()})
        self.assertEqual(data['eligible_projects'][0]['templates'],data['current_decision']['platforms'])
        self.assertEqual([a['id'] for a in data['eligible_projects'][0]['assets']],ids)
        self.assertEqual(data['locked_visual_package'],{'asset_ids':ids,'image_order':ids,'cover_asset':ids[0],'platform_overrides':{}})
        self.assertEqual([row['asset_id'] for row in data['visual_analysis']],ids)
        self.assertIn('gray hard flooring',data['independent_review_findings'][0]['message'])
        for required in ('reason (string)','risks (array)','confidence (JSON number','not a nested decision'):
            self.assertIn(required,captured[0]['instruction'])
        self.assertTrue(captured[0]['options']['force_regenerate'])
        self.assertEqual(calls.count('review'),4)

    def test_review_recomposition_retries_invalid_schema_once_without_unlocking_fields(self):
        def revise(value,attempt):
            if attempt==1:return {'decision':value}
            for draft in value['platforms'].values():draft['body']='Gray hard flooring anchors the room.'
            return value
        original,captured,calls,saved=self.run_review_recomposition(revise)
        self.assertEqual(len(captured),2);saved.assert_called_once()
        self.assertEqual(captured[0]['data'],captured[1]['data'])
        self.assertIn('invalid_decision',captured[1]['instruction'])
        self.assertEqual(calls.count('editor'),3)

    def test_review_recomposition_schema_retry_is_bounded(self):
        from model_adapter import AIUnavailable
        attempts=[]
        def invalid(value,attempt):attempts.append(attempt);return {'decision':value}
        with self.assertRaisesRegex(AIUnavailable,'invalid_decision'):
            self.run_review_recomposition(invalid)
        self.assertEqual(attempts,[1,2])

    def test_review_recomposition_still_rejects_visual_or_metadata_changes(self):
        from model_adapter import AIUnavailable
        mutations={'asset_ids':list(reversed([f'a{i}' for i in range(9)])),
                   'cover_asset':'a1','image_order':list(reversed([f'a{i}' for i in range(9)])),
                   'hashtags':['changed'],'source_url':'https://other.example.com'}
        for field,value in mutations.items():
            attempts=[]
            def revise(decision,attempt):
                attempts.append(attempt)
                for draft in decision['platforms'].values():
                    draft['body']='Gray hard flooring anchors the room.';draft[field]=value
                return decision
            with self.subTest(field=field),self.assertRaises(AIUnavailable):self.run_review_recomposition(revise)
            self.assertEqual(attempts,[1])

    def test_shared_visual_package_normalizes_platform_order_to_one_canonical_order(self):
        ids=[f'a{i}' for i in range(9)]
        platforms={pl:{'asset_ids':ids.copy(),'image_order':(ids if pl=='douyin' else list(reversed(ids))),
                       'cover_asset':ids[0]} for pl in ('douyin','xiaohongshu')}
        package=shared_visual_package(platforms)
        self.assertEqual(package['image_order'],ids)
        self.assertEqual(platforms['douyin']['image_order'],ids)
        self.assertEqual(platforms['xiaohongshu']['image_order'],ids)
        self.assertEqual(package['platform_overrides'],{})

    def test_content_recovery_ignores_legacy_text_and_filters_structured_visual_analysis(self):
        ids={'a1','a2'}
        self.assertEqual(selected_visual_analysis('legacy plain-text visual notes',ids),[])
        rows=[{'asset_id':'a1','observation':'visible detail'},{'asset_id':'other','observation':'unselected'}]
        self.assertEqual(selected_visual_analysis(__import__('json').dumps(rows),ids),[rows[0]])

    def test_review_visuals_sends_one_hash_checked_contact_sheet_for_all_nine_images(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'media').mkdir();rows=[];assets=[]
            for i in range(9):
                asset_id=f'asset-{i}';path=root/'media'/f'{i}.png'
                Image.new('RGB',(32,24),(i*20,40,90)).save(path);raw=path.read_bytes()
                rows.append({'id':asset_id,'data':{'path':f'media/{i}.png'}})
                assets.append({'id':asset_id,'sha256':hashlib.sha256(raw).hexdigest()})
            class App:
                def __init__(self):self.root=root
                def rows(self,table):return rows if table=='assets' else []
            blocks=review_visuals(App(),{'assets':assets},10)
            self.assertEqual([x['type'] for x in blocks],['input_text','input_image'])
            self.assertTrue(all(f'asset-{i}' in blocks[0]['text'] for i in range(9)))
            raw=base64.b64decode(blocks[1]['image_url'].split(',',1)[1])
            with Image.open(io.BytesIO(raw)) as sheet:self.assertEqual(sheet.size,(2048,1536))

    def test_one_rejected_visual_is_excluded_only_when_nine_remain(self):
        candidate={'assets':[{'id':f'a{i}'} for i in range(10)]}
        observations=[{'asset_id':f'a{i}'} for i in range(9)]
        self.assertEqual([a['id'] for a in retain_nine_visual_assets(candidate,observations)['assets']],[f'a{i}' for i in range(9)])
        from model_adapter import AIUnavailable
        with self.assertRaisesRegex(AIUnavailable,'visual_qualified_assets_below_nine'):
            retain_nine_visual_assets({'assets':[{'id':f'a{i}'} for i in range(9)]},observations[:-1])

    def test_review_payload_and_prompt_are_limited_to_copy_quality_and_visible_images(self):
        assets=[{'id':f'a{i}'} for i in range(9)]
        draft={'selected_project':'p','platforms':{
            'douyin':{'title':'title one','body':'copy one','asset_ids':[a['id'] for a in assets],
                      'hashtags':['建筑'],'publication_limitation':'rights_pending','source_url':'https://example.com'},
            'xiaohongshu':{'title':'title two','body':'copy two','asset_ids':[a['id'] for a in assets],
                           'hashtags':['空间'],'publication_limitation':'rights_pending','source_url':'https://example.com'}}}
        batch=assets[:5];payload=review_payload(draft,batch)
        self.assertEqual(payload['visible_asset_ids'],[a['id'] for a in batch])
        self.assertEqual([c['selected_asset_ids'] for c in payload['copies']],[draft['platforms'][p]['asset_ids'] for p in ('douyin','xiaohongshu')])
        self.assertEqual(payload['copies'][0]['body'],'copy one')
        self.assertNotIn('platforms',payload)
        self.assertNotIn('source_url',str(payload));self.assertNotIn('rights_pending',str(payload))
        self.assertIn('image_text_mismatch',REVIEW_INSTRUCTION);self.assertIn('content_quality',REVIEW_INSTRUCTION)
        self.assertIn('Do not investigate or judge source attribution',REVIEW_INSTRUCTION)

    def test_editor_contract_rejects_nested_templates_and_non_string_reason(self):
        from model_adapter import AIUnavailable
        assets=[{'id':f'a{i}'} for i in range(9)]
        data={'eligible_projects':[{'id':'p','assets':assets,'facts':[{'id':'f'}],
                                    'templates':{pl:{'rule_version':'v1','attribution':'source','source_url':'https://example.com'} for pl in ('douyin','xiaohongshu')}}]}
        draft={'selected_project':'p','reason':'reviewed','risks':[],'confidence':0.8,'platforms':{}}
        for pl in ('douyin','xiaohongshu'):
            draft['platforms'][pl]={'title':'title','body':'body','attribution':'source','source_url':'https://example.com',
                                    'asset_ids':[a['id'] for a in assets],'cover_asset':'a0','fact_ids':['f'],'platform':pl,
                                    'rule_version':'v1'}
        validate_editor(draft,data)
        nested={**draft,'platforms':{pl:{'template':value} for pl,value in draft['platforms'].items()}}
        with self.assertRaisesRegex(AIUnavailable,'missing_draft_field'):validate_editor(nested,data)
        with self.assertRaisesRegex(AIUnavailable,'invalid_decision'):validate_editor({**draft,'reason':{'p':'bad'}},data)

    def test_editor_rejects_internal_sources_and_generic_or_repeated_openings(self):
        from model_adapter import AIUnavailable
        assets=[{'id':f'a{i}'} for i in range(9)]
        data={'eligible_projects':[{'id':'p','assets':assets,'facts':[{'id':'f'}],
                                    'templates':{pl:{'rule_version':'v1','attribution':'source','source_url':'https://example.com'} for pl in ('douyin','xiaohongshu')}}]}
        draft={'selected_project':'p','reason':'reviewed','risks':[],'confidence':0.8,'platforms':{}}
        for pl in ('douyin','xiaohongshu'):
            draft['platforms'][pl]={'title':'title','body':'A considered opening. Then more copy.','attribution':'source','source_url':'https://example.com',
                                    'asset_ids':[a['id'] for a in assets],'cover_asset':'a0','fact_ids':['f'],'platform':pl,'rule_version':'v1'}
        for phrase,code in [('公开来源页面标题：Example','internal_source_language_in_final_copy'),('这组图片呈现了明亮的空间。','generic_copy_opening')]:
            bad={**draft,'platforms':{pl:{**value,'body':phrase} for pl,value in draft['platforms'].items()}}
            with self.assertRaisesRegex(AIUnavailable,code):validate_editor(bad,data)
        repeated={**draft,'platforms':{pl:{**value,'body':'A considered opening! Then more copy.'} for pl,value in draft['platforms'].items()}}
        data['recent_copy_openings']=['aconsideredopening']
        with self.assertRaisesRegex(AIUnavailable,'repeated_copy_opening'):validate_editor(repeated,data)

    def test_missing_initial_revisions_are_created_from_composed_templates(self):
        class App:
            def __init__(self):self.revisions={}
            def rows(self,table):return [{'id':'p','data':{'template':{'douyin':{'title':'d'},'xiaohongshu':{'title':'x'}}}}]
            def generate(self,pid):return 'MH-P'
            def latest(self,cid,platform):
                if platform not in self.revisions:raise ValueError('content version missing')
                return {'data':self.revisions[platform]}
            def add_revision(self,cid,platform,payload):self.revisions[platform]=payload
        app=App()
        self.assertEqual(initialize_production_content(app,'p'),'MH-P')
        self.assertEqual(app.revisions,{'douyin':{'title':'d'},'xiaohongshu':{'title':'x'}})

    def test_manual_and_auto_slot_initialization_select_one_shared_visual_package(self):
        from datetime import datetime,timezone
        with tempfile.TemporaryDirectory() as directory:
            app=init_mock(Path(directory)/'live_ai',base=Path.cwd(),count=2)
            try:
                for pid,plan_id,automated in (('mock-01','week-2026-09-28-batch-test',False),
                                              ('mock-02','week-2026-09-28',True)):
                    ids=[a['id'] for a in app.rows('assets') if a['project_id']==pid]
                    app.weekly_slot_context={'plan_id':plan_id,'day':'2026-09-28','role':'primary'}
                    with patch.object(app,'select_assets',side_effect=lambda project,platform: ids if platform=='douyin' else list(reversed(ids))) as select, \
                         patch('six_project_production.prepare_existing'), \
                         patch('six_project_production.decision_valid',return_value=True), \
                         patch('six_project_production.ResponsesAdapter',side_effect=AssertionError('AI must not be called')):
                        result=produce(app,pid,datetime.now(timezone.utc),auto_approve=False,automated=automated)
                    self.assertEqual(result['status'],'production_complete')
                    self.assertEqual(select.call_count,1)
                    drafts={pl:app.latest(result['content_id'],pl)['data'] for pl in ('douyin','xiaohongshu')}
                    for field in ('asset_ids','cover_asset'):
                        self.assertEqual(drafts['douyin'].get(field),drafts['xiaohongshu'].get(field),field)
                    self.assertEqual(drafts['douyin']['asset_ids'],ids)
                    self.assertEqual(drafts['douyin']['cover_asset'],ids[0])
                    self.assertEqual(app.visual_package(result['content_id'])['image_order'],ids)
            finally:app.close()

    def test_existing_platform_templates_are_normalized_to_their_shared_package(self):
        with tempfile.TemporaryDirectory() as directory:
            app=init_mock(Path(directory)/'live_ai',base=Path.cwd(),count=1)
            try:
                app.generate('mock-01','template-base')
                project=next(p['data'] for p in app.rows('projects') if p['id']=='mock-01')
                ids=project['template']['douyin']['asset_ids']
                project['template']['xiaohongshu'].update(asset_ids=list(reversed(ids)),
                    cover_asset=ids[-1],image_order=list(reversed(ids)))
                with app.db:app.db.execute('UPDATE projects SET data=? WHERE id=?',(json.dumps(project),'mock-01'))
                cid=app.generate('mock-01','legacy-template-slot')
                drafts={pl:app.latest(cid,pl)['data'] for pl in ('douyin','xiaohongshu')}
                self.assertEqual(drafts['douyin']['asset_ids'],drafts['xiaohongshu']['asset_ids'])
                self.assertEqual(drafts['douyin']['cover_asset'],drafts['xiaohongshu']['cover_asset'])
                self.assertEqual(app.visual_package(cid)['image_order'],ids)
            finally:app.close()

    def test_recovery_keeps_existing_shared_visual_package_without_reselecting(self):
        import json
        from datetime import datetime,timezone
        from six_project_production import recover_content
        with tempfile.TemporaryDirectory() as directory:
            app=init_mock(Path(directory)/'live_ai',base=Path.cwd(),count=1)
            try:
                from model_adapter import schema
                schema(app)
                cid=app.generate('mock-01','recovery-content')
                drafts={pl:app.latest(cid,pl)['data'] for pl in ('douyin','xiaohongshu')}
                ids=drafts['douyin']['asset_ids']
                result={'selected_project':'mock-01','platforms':drafts,'independent_review':
                        {'approved':True,'issues':[],'reviewed_asset_ids':ids}}
                with app.db:
                    app.db.execute('INSERT INTO ai_decisions VALUES(?,?,?,?,?,?,?,?)',
                        ('recovery-test',datetime.now(timezone.utc).isoformat(),'production','daily','input',
                         json.dumps({'project_evidence':{'mock-01':'verified'}}),json.dumps(result),json.dumps(['completed-call'])))
                app.weekly_slot_context={'content_id':cid}
                with patch('six_project_production.prepare_existing'), \
                     patch('six_project_production.production_candidate',return_value={'assets':[{'id':x} for x in ids]}), \
                     patch('nine_image_ai.blocking_review_issues',return_value=[]), \
                     patch.object(app,'select_assets',side_effect=AssertionError('Recovery must reuse existing visuals')):
                    recovered=recover_content(app,'mock-01',datetime.now(timezone.utc))
                self.assertEqual(recovered['status'],'production_complete')
                current={pl:app.latest(cid,pl)['data'] for pl in ('douyin','xiaohongshu')}
                for field in ('asset_ids','cover_asset'):
                    self.assertEqual(current['douyin'].get(field),current['xiaohongshu'].get(field),field)
                self.assertEqual(app.visual_package(cid)['image_order'],ids)
            finally:app.close()

    def test_weekly_slots_get_immutable_content_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            app=init_mock(Path(directory)/'live_ai',base=Path.cwd(),count=1)
            try:
                app.weekly_slot_context={'plan_id':'week-2026-09-28','day':'2026-09-28','role':'primary'}
                first=initialize_production_content(app,'mock-01')
                app.weekly_slot_context={'plan_id':'week-2026-10-05','day':'2026-10-05','role':'primary'}
                second=initialize_production_content(app,'mock-01')
                self.assertNotEqual(first,second)
                self.assertEqual(app.db.execute('SELECT COUNT(*) FROM contents WHERE project_id=?',('mock-01',)).fetchone()[0],2)
            finally:app.close()

    def test_transfer_initializes_both_platform_revisions_without_ai(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            public=init_mock(root/'public_test',base=Path.cwd(),count=1)
            app=init_mock(root/'live_ai',base=Path.cwd(),count=0)
            try:
                with patch('six_project_production.restore_missing'), patch('six_project_production.ResponsesAdapter',side_effect=AssertionError('AI must not be called')):
                    accepted=transfer(public,app,'mock-01')
                cid='MH-MOCK-01'
                self.assertEqual(len(accepted),9)
                self.assertEqual([app.latest(cid,p)['version'] for p in ('douyin','xiaohongshu')],[1,1])
                drafts={pl:app.latest(cid,pl)['data'] for pl in ('douyin','xiaohongshu')}
                for field in ('asset_ids','cover_asset'):
                    self.assertEqual(drafts['douyin'].get(field),drafts['xiaohongshu'].get(field),field)
                self.assertEqual(app.visual_package(cid)['image_order'],drafts['douyin']['asset_ids'])
            finally:
                public.close();app.close()

    def test_recoverable_template_none_resumes_with_initial_revisions_without_ai(self):
        with tempfile.TemporaryDirectory() as directory:
            app=init_mock(Path(directory)/'live_ai',base=Path.cwd(),count=1)
            try:
                with patch('six_project_production.restore_missing'), patch('cloud_v1.hydrate'), \
                     patch('six_project_production.decision_valid',return_value=True), \
                     patch('six_project_production.ResponsesAdapter',side_effect=AssertionError('AI must not be called')):
                    result=produce(app,'mock-01',__import__('datetime').datetime.now(__import__('datetime').timezone.utc),auto_approve=False,automated=True)
                self.assertTrue(result['content_id'])
                self.assertEqual([app.latest(result['content_id'],p)['version'] for p in ('douyin','xiaohongshu')],[1,1])
            finally:app.close()

    def test_paused_project_does_not_stop_independent_targets(self):
        # Production loop behavior is deliberately encoded in source because
        # execute() owns external persistence and is covered end-to-end in CI.
        source=__import__('inspect').getsource(__import__('six_project_production').execute)
        self.assertNotIn("if result['status']=='paused':break",source)

    def test_durable_candidates_do_not_depend_on_short_term_cache(self):
        assets=[]
        for project,count in (('qualified',9),('short',8)):
            assets += [{'id':f'{project}-{i}','project_id':project,
                        'data':{'durable_store':'private_github_release_v1','path':f'media/{project}-{i}.jpg'}}
                       for i in range(count)]
        self.assertEqual(durable_candidates(FakeApp(assets)),['qualified'])

    def test_project_identity_matches_id_canonical_url_source_id_and_normalized_name(self):
        cases=[
            ({'id':'same-id','data':{}},{'id':'same-id','data':{}},'project id'),
            ({'id':'old','data':{'canonical_source_id':'site:42'}},{'id':'new','data':{'canonical_source_id':'SITE:42'}},'canonical source id'),
            ({'id':'old','data':{'source':'https://www.Example.com/projects/eleven50/?utm_source=x'}},{'id':'new','data':{'source':'https://example.com/projects/eleven50'}},'source URL'),
            ({'id':'old','data':{'name':'Eleven 50'}},{'id':'new','data':{'name':'eleven-50'}},'normalized project name'),
        ]
        for left,right,label in cases:
            with self.subTest(identity=label):self.assertTrue(project_identity(left)&project_identity(right))

    def test_durable_candidates_permanently_exclude_projects_in_content_inventory(self):
        import sqlite3
        class Projects:
            def __init__(self,projects,assets):self.projects=projects;self.assets=assets
            def rows(self,table):
                return self.projects if table=='projects' else [{'id':'fact','project_id':'new','data':{'verified':True,'source':'https://example.com/project'}}] if table=='facts' else self.assets
            def setting(self,key):return {}
        class History:
            def __init__(self):
                self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row
                self.db.executescript('CREATE TABLE weekly_plans(id,updated_at,started_at,week_start); CREATE TABLE weekly_slots(plan_id,project_id,status,content_id);')
                self.db.execute("INSERT INTO weekly_plans VALUES('old','2026-07-01T00:00:00+00:00','2026-07-01T00:00:00+00:00','2026-06-29')")
                self.db.execute("INSERT INTO weekly_slots VALUES('old','old','production_complete',NULL)");self.db.commit()
            def rows(self,table):return [{'id':'old','data':{'name':'Eleven 50','source':'https://www.example.com/project'}}]
        assets=[{'id':f'a{i}','project_id':'new','data':{'durable_store':'private_github_release_v1','path':f'media/{i}.jpg'}} for i in range(9)]
        candidates=Projects([{'id':'new','data':{'name':'eleven-50','source':'https://example.com/project/'}}],assets)
        history=History()
        from datetime import datetime,timezone
        now=datetime(2026,9,28,tzinfo=timezone.utc)
        self.assertEqual(durable_candidates(candidates,history_app=history,now=now),[])
        history.db.execute("UPDATE weekly_plans SET updated_at='2026-01-01T00:00:00+00:00'");history.db.commit()
        self.assertEqual(durable_candidates(candidates,history_app=history,now=now),[])

    def test_existing_project_restores_before_nine_image_assessment(self):
        assets=[{'id':f'a{i}','project_id':'villa','data':{'durable_store':'private_github_release_v1'}} for i in range(9)]
        app=FakeApp(assets);order=[]
        def restore(*args,**kwargs):order.append('restore')
        def assess(*args,**kwargs):
            order.append('assess');return {'accepted_ids':[a['id'] for a in assets]}
        with patch('six_project_production.restore_missing',restore), patch('six_project_production.assess',assess), patch('cloud_v1.hydrate',lambda *args:order.append('hydrate')):
            accepted=prepare_existing(app,'villa')
        self.assertEqual(order,['restore','hydrate','assess'])
        self.assertEqual(len(accepted),9)

    def test_candidate_does_not_require_review_to_be_complete_before_ai(self):
        class CandidateApp:
            def rows(self,table):
                if table=='projects':return [{'id':'p','data':{'topic':'study'}}]
                if table=='facts':return [{'id':'f','project_id':'p','data':{'verified':True,'source':'https://example.com'}}]
                return [{'id':f'a{i}','project_id':'p','data':{'sha256':str(i),'path':f'media/a{i}.jpg','public_status':'public_source','ai_processing_allowed':True}} for i in range(9)]
            def generate(self,pid):return 'MH-P'
            def latest(self,cid,platform):return {'data':{'rule_version':'v1'}}
            def review(self,*args,**kwargs):return {'status':'blocked'}
            def publish_rights_status(self,*args):return {'status':'rights_pending'}
        candidate=production_candidate(CandidateApp(),'p')
        self.assertEqual(len(candidate['assets']),9)
        self.assertEqual(candidate['review'],{'douyin':'blocked','xiaohongshu':'blocked'})

    def test_publication_block_does_not_reclassify_reviewed_private_content(self):
        from datetime import datetime,timezone
        class ReusedApp:
            def __init__(self):self.production_progress={}
            def review(self,cid,platform):return {'status':'blocked','hard_blocks':[{'code':'facts'}]}
            def publish_rights_status(self,pid,platform):return {'status':'rights_pending'}
        app=ReusedApp()
        with patch('six_project_production.prepare_existing'), \
             patch('six_project_production.initialize_production_content',return_value='MH-P'), \
             patch('six_project_production.decision_valid',return_value=True):
            result=produce(app,'p',datetime.now(timezone.utc),auto_approve=False)
        self.assertEqual(result['status'],'production_complete')
        self.assertEqual(result['review']['douyin']['status'],'blocked')
        self.assertEqual(result['rights_status'],{'douyin':'rights_pending','xiaohongshu':'rights_pending'})


if __name__=='__main__':unittest.main()
