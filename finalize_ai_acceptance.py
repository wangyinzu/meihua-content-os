"""One-time offline acceptance finalization. No model or publishing calls."""
import json,os
from pathlib import Path
from pipeline import Runtime
from persistence import GitHubBranchStore,export_state
from live_ai_dry_run import authorized_budget_config
from ai_guardrails import check_budget,GuardBlocked
from datetime import datetime,timezone


def execute(root):
    assert not os.environ.get('AI_API_KEY'), 'finalization_must_have_no_ai_secret'
    root=Path(root);before=export_state(root)
    app=Runtime(root/'live_ai')
    try:
        path=app.root/'ai_config.json';config=json.loads(path.read_text(encoding='utf-8'))
        prior=dict(config)
        # Restore the independently configured day/week caps inadvertently expanded
        # by run 35084353949. Preserve all usage and successful review records.
        config=authorized_budget_config(config,20)
        config.update(daily_cost=10,weekly_cost=10)
        path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
        assert app.config['publishing_disabled'] is True
        assert app.db.execute('SELECT COUNT(*) FROM publish_jobs').fetchone()[0]==0
        decision=json.loads(app.db.execute('SELECT result FROM ai_decisions WHERE id=?',
            ('6f16b25728ebbaa8193aa4853282dfc6a773ef2acc6d8aac4a2e938d107f57be',)).fetchone()[0])
        from nine_image_ai import blocking_review_issues
        assert not blocking_review_issues(decision['independent_review'])
        reviews={}
        for platform in ('douyin','xiaohongshu'):
            reviews[platform]=json.loads(app.db.execute('SELECT data FROM reviews WHERE content_id=? AND platform=? ORDER BY id DESC LIMIT 1',('MH-VILLA-DR',platform)).fetchone()[0])
            assert reviews[platform]['status'] in ('rights_pending','needs_approval')
            assert reviews[platform]['publication_allowed'] is False
        calls=[dict(r) for r in app.db.execute('SELECT * FROM ai_calls')]
        assert len(calls)==11
        try:check_budget(app,{'now':datetime.now(timezone.utc),'estimated_cost':1.5},config)
        except GuardBlocked as e:blocked=str(e)
        else:raise AssertionError('unchanged_period_budget_should_block_new_calls')
        with app.db:app.event('budget_scope_correction',{'source_run':'35084353949','prior_config':prior,'corrected_config':config,
            'explanation':'Only cumulative cap was authorized; restore day/week caps. Review completed before cancellation. All eleven calls retained.',
            'new_ai_calls':0,'publishing_enabled':False})
        report={'status':'production_complete','reviews':reviews,'decision_id':'6f16b25728ebbaa8193aa4853282dfc6a773ef2acc6d8aac4a2e938d107f57be',
            'new_ai_calls':0,'total_recorded_calls':len(calls),'new_call_guard':blocked,
            'budget_config':{'dry_run_total_cost':20,'daily_cost':10,'weekly_cost':10},
            'real_publishing_enabled':False,'publish_jobs':0,
            'preview':{p:app.latest('MH-VILLA-DR',p)['data'] for p in reviews}}
    finally:app.close()
    payload=export_state(root)
    for ns in before['state']:
        if ns!='live_ai':assert before['state'][ns]==payload['state'][ns]
    store=GitHubBranchStore();report['durable_commit']=store.save(payload)
    assert store.load()['sha256']==payload['sha256']
    report['durable_readback']='passed';report['other_namespace_unchanged']=True
    (root/'final_acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':execute(Path('runtime'))
