import unittest
from unittest.mock import patch
from datetime import datetime,timezone
from test_upstream_errors import UpstreamTests
from ai_guardrails import check_budget,GuardBlocked
from model_adapter import ResponsesAdapter,AIUnavailable
from upstream_errors import SupplierUpstreamError


class BudgetResumeTests(UpstreamTests):
    def test_preparation_scope_preserves_hard_rules(self):
        from live_ai_dry_run import preparation_instruction
        self.assertEqual(preparation_instruction('screen','original'),'original')
        for task in ('editor','review'):
            p=preparation_instruction(task,'original')
            self.assertTrue(p.startswith('original'))
            for phrase in ('never claim authorization','explicit source prohibitions','paid-use restrictions','takedown','Keep attribution and source_url unchanged','platforms must be an empty object'):
                self.assertIn(phrase,p)
    def test_default_five_and_explicit_ten(self):
        def fail():raise SupplierUpstreamError()
        with self.assertRaises(AIUnavailable):self.invoke(fail)
        p={'now':datetime.now(timezone.utc),'estimated_cost':1.5}
        with self.assertRaisesRegex(GuardBlocked,'budget_blocked'):check_budget(self.app,p,self.config)
        config=dict(self.config,dry_run_total_cost=10,daily_cost=10,weekly_cost=10)
        check_budget(self.app,p,config)
        with self.assertRaisesRegex(GuardBlocked,'invalid_dry_run_total_budget'):
            check_budget(self.app,p,dict(config,dry_run_total_cost=11))
        p['estimated_cost']=6
        with self.assertRaisesRegex(GuardBlocked,'budget_blocked'):check_budget(self.app,p,config)
    def test_continuation_only_two_attempts(self):
        calls=[]
        def fail(*args):calls.append(1);raise SupplierUpstreamError()
        adapter=ResponsesAdapter(self.app,transport=fail,sleeper=lambda _:None)
        adapter.upstream_attempt_limit=2
        with self.assertRaisesRegex(AIUnavailable,'upstream_error'):adapter.call('editor','main',{},self.now,'JSON')
        self.assertEqual(len(calls),2)


for name in list(UpstreamTests.__dict__):
    if name.startswith('test_') and name not in BudgetResumeTests.__dict__:setattr(BudgetResumeTests,name,None)
del UpstreamTests

if __name__=='__main__':unittest.main()
