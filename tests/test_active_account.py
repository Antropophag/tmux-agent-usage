"""Regression: Pi profiles must never share credentials or usage caches."""
import importlib.util
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('subscriptions', ROOT / 'scripts/subscriptions.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
CONTEXT_SPEC = importlib.util.spec_from_file_location('context', ROOT / 'scripts/context.py')
CONTEXT = importlib.util.module_from_spec(CONTEXT_SPEC)
CONTEXT_SPEC.loader.exec_module(CONTEXT)


class ActiveAccountTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ('PI_CODING_AGENT_DIR', 'AGENT_USAGE_CACHE_DIR', 'AGENT_USAGE_PROFILE_UNKNOWN'):
            os.environ.pop(name, None)

    def test_unknown_profile_never_reads_default_credentials(self):
        with patch.dict(os.environ, AGENT_USAGE_PROFILE_UNKNOWN='1'):
            with patch.object(MODULE, 'load_json') as load:
                with self.assertRaisesRegex(MODULE.UsageError, 'unknown_profile'):
                    MODULE.fetch_chatgpt(Path('/unused'))
                load.assert_not_called()

    def test_cursor_uses_selected_profile_too(self):
        with patch.dict(os.environ, PI_CODING_AGENT_DIR='/profiles/brother'):
            with patch.object(MODULE, 'load_json', return_value={}) as load:
                with self.assertRaisesRegex(MODULE.UsageError, 'missing_auth'):
                    MODULE.fetch_cursor(Path('/home/personal'), '')
                load.assert_called_once_with(Path('/profiles/brother/auth.json'))

    def run_collector(self, home):
        with patch.object(MODULE.Path, 'home', return_value=home), \
                patch.object(sys, 'argv', ['subscriptions.py', '--providers', 'chatgpt', '--force']), \
                patch.dict(sys.modules, context=CONTEXT):
            MODULE.main()

    def test_account_change_during_collection_uses_the_hashed_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / '.pi/agent'
            profile.mkdir(parents=True)
            auth = profile / 'auth.json'
            auth.write_text(json.dumps({'openai-codex': {'access': 'a-token', 'accountId': 'a'}}))
            cache_a = CONTEXT.cache_directory(home, profile)
            original_fetch = MODULE.fetch_chatgpt

            def switch_before_fetch(*args, **kwargs):
                auth.write_text(json.dumps({'openai-codex': {'access': 'b-token', 'accountId': 'b'}}))
                return original_fetch(*args, **kwargs)

            response = {'rate_limit': {'primary_window': {
                'used_percent': 17, 'limit_window_seconds': 604800}}}
            with patch.object(MODULE, 'fetch_chatgpt', side_effect=switch_before_fetch), \
                    patch.object(MODULE, 'request', return_value=response) as request:
                self.run_collector(home)
            self.assertIn('ChatGPT-Account-Id: a', request.call_args.args[1])
            self.assertEqual(MODULE.read_cache(cache_a / 'chatgpt')['WEEK_PCT'], '17')

    def test_collector_does_not_trust_cache_of_a_previous_login(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / '.pi/agent'
            profile.mkdir(parents=True)
            auth = profile / 'auth.json'
            auth.write_text(json.dumps({'openai-codex': {'access': 'a-token', 'accountId': 'a'}}))
            cache_a = CONTEXT.cache_directory(home, profile)
            auth.write_text(json.dumps({'openai-codex': {'access': 'b-token', 'accountId': 'b'}}))
            cache_b = CONTEXT.cache_directory(home, profile)
            response = {'rate_limit': {'primary_window': {
                'used_percent': 71, 'limit_window_seconds': 604800}}}
            with patch.dict(os.environ, AGENT_USAGE_CACHE_DIR=str(cache_a)), \
                    patch.object(MODULE, 'request', return_value=response):
                self.run_collector(home)
            self.assertFalse((cache_a / 'chatgpt').exists())
            self.assertEqual(MODULE.read_cache(cache_b / 'chatgpt')['WEEK_PCT'], '71')

    def test_selected_pi_profile_supplies_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            for profile, account in [('.pi', 'personal'), ('.pi-a', 'brother')]:
                auth = home / profile / 'agent/auth.json'
                auth.parent.mkdir(parents=True)
                auth.write_text(json.dumps({'openai-codex': {
                    'access': account + '-token', 'accountId': account}}))
            response = {'rate_limit': {'primary_window': {
                'used_percent': 17, 'limit_window_seconds': 604800}}}
            with patch.dict(os.environ, PI_CODING_AGENT_DIR=str(home / '.pi-a/agent')):
                with patch.object(MODULE, 'request', return_value=response) as request:
                    MODULE.fetch_chatgpt(home)
                self.assertIn('ChatGPT-Account-Id: brother', request.call_args.args[1])
                self.assertNotIn('Authorization: Bearer personal-token', request.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
