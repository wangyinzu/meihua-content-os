import unittest

from provider_smoke import MODEL, validate_bypass


class ProviderSmokeTests(unittest.TestCase):
    def test_bypass_is_closed_by_default(self):
        with self.assertRaisesRegex(SystemExit, 'test_smoke_bypass_not_enabled'):
            validate_bypass({})

    def test_bypass_requires_manual_dispatch(self):
        env = {'MEIHUA_TEST_SMOKE_BYPASS': 'true', 'GITHUB_EVENT_NAME': 'schedule',
               'MEIHUA_TEST_SMOKE_MAX_CALLS': '1', 'MODEL_FAST': MODEL,
               'MODEL_MAIN': MODEL, 'MODEL_REASONING': MODEL, 'AI_API_KEY': 'test'}
        with self.assertRaisesRegex(SystemExit, 'test_smoke_requires_manual_dispatch'):
            validate_bypass(env)

    def test_bypass_rejects_more_than_one_call(self):
        env = {'MEIHUA_TEST_SMOKE_BYPASS': 'true', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
               'MEIHUA_TEST_SMOKE_MAX_CALLS': '2', 'MODEL_FAST': MODEL,
               'MODEL_MAIN': MODEL, 'MODEL_REASONING': MODEL, 'AI_API_KEY': 'test'}
        with self.assertRaisesRegex(SystemExit, 'test_smoke_call_limit_must_be_one'):
            validate_bypass(env)

    def test_bypass_accepts_explicit_one_call_request(self):
        env = {'MEIHUA_TEST_SMOKE_BYPASS': 'true', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
               'MEIHUA_TEST_SMOKE_MAX_CALLS': '1', 'MODEL_FAST': MODEL,
               'MODEL_MAIN': MODEL, 'MODEL_REASONING': MODEL, 'AI_API_KEY': 'test'}
        validate_bypass(env)


if __name__ == '__main__':
    unittest.main()
