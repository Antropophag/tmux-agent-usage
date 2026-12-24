"""Pane process discovery and profile-isolated wrapper regression tests."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('context', ROOT / 'scripts/context.py')
CONTEXT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CONTEXT)


class ContextDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path('/home/tester')
        self.processes = {
            10: (1, 'ttys001', '/bin/zsh'),
            11: (10, 'ttys001', 'pi'),
            12: (11, 'ttys001', 'pi'),
            20: (1, 'ttys002', '/bin/zsh'),
            21: (20, 'ttys002', 'pi'),
        }

    def test_rootmost_pi_wins_over_nested_subagent_and_other_pane(self):
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.object(CONTEXT, 'process_environment', return_value={'PI_CODING_AGENT_DIR': '/profiles/main agent'}) as environment, \
                patch.dict(os.environ, PI_CODING_AGENT_DIR='/profiles/server'):
            self.assertEqual(CONTEXT.discover_profile(self.home, 10, '/dev/ttys001'), Path('/profiles/main agent'))
        environment.assert_called_once_with(11)

    def test_tree_precedes_an_unrelated_pi_on_same_tty(self):
        self.processes[30] = (1, 'ttys001', 'pi')
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.object(CONTEXT, 'process_environment', return_value={'PI_CODING_AGENT_DIR': '/profiles/main'}) as environment:
            self.assertEqual(CONTEXT.discover_profile(self.home, 10, '/dev/ttys001'), Path('/profiles/main'))
        environment.assert_called_once_with(11)

    def test_matching_tty_finds_reparented_pi(self):
        self.processes[11] = (1, 'ttys001', 'pi')
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.object(CONTEXT, 'process_environment', return_value={'PI_CODING_AGENT_DIR': '/profiles/reparented'}) as environment:
            self.assertEqual(CONTEXT.discover_profile(self.home, 10, '/dev/ttys001'), Path('/profiles/reparented'))
        environment.assert_called_once_with(11)

    def test_ambiguous_rootmost_pi_is_unknown(self):
        self.processes[13] = (10, 'ttys001', 'pi')
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.object(CONTEXT, 'process_environment') as environment:
            self.assertIsNone(CONTEXT.discover_profile(self.home, 10))
        environment.assert_not_called()

    def test_no_pi_uses_default_not_server_profile_or_other_pane(self):
        del self.processes[11]
        del self.processes[12]
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.dict(os.environ, PI_CODING_AGENT_DIR='/profiles/server'):
            self.assertEqual(CONTEXT.discover_profile(self.home, 10, '/dev/ttys001'), self.home / '.pi/agent')

    def test_default_profile_comes_from_selected_process_home(self):
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.object(CONTEXT, 'process_environment', return_value={'HOME': '/home/pi-user'}), \
                patch.dict(os.environ, PI_CODING_AGENT_DIR='/profiles/server'):
            self.assertEqual(CONTEXT.discover_profile(self.home, 10), Path('/home/pi-user/.pi/agent').resolve())

    def test_unreadable_or_invalid_active_profile_never_falls_back(self):
        for environment in (None, {'PI_CODING_AGENT_DIR': 'relative'},
                            {'PI_CODING_AGENT_DIR': '/profiles/bad\npath'}):
            with self.subTest(environment=environment), \
                    patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                    patch.object(CONTEXT, 'process_environment', return_value=environment), \
                    patch.dict(os.environ, PI_CODING_AGENT_DIR='/profiles/server'):
                self.assertIsNone(CONTEXT.discover_profile(self.home, 10))

    def test_failed_or_missing_pane_snapshot_is_unknown(self):
        for processes in (None, {}, {20: (1, 'ttys002', 'pi')}):
            with self.subTest(processes=processes), patch.object(CONTEXT, 'process_table', return_value=processes):
                self.assertIsNone(CONTEXT.discover_profile(self.home, 10, '/dev/ttys001'))

    def test_standalone_honors_profile_and_unknown_flag(self):
        with patch.dict(os.environ, {'PI_CODING_AGENT_DIR': '/profiles/direct agent'}, clear=True):
            self.assertEqual(CONTEXT.discover_profile(self.home), Path('/profiles/direct agent'))
            with patch.dict(os.environ, AGENT_USAGE_PROFILE_UNKNOWN='1'):
                self.assertIsNone(CONTEXT.discover_profile(self.home))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(CONTEXT.discover_profile(self.home), (self.home / '.pi/agent').resolve())

    def test_empty_profile_uses_default_unless_explicitly_unknown(self):
        expected = (self.home / '.pi/agent').resolve()
        with patch.dict(os.environ, {'PI_CODING_AGENT_DIR': ''}, clear=True):
            self.assertEqual(CONTEXT.discover_profile(self.home), expected)
            with patch.dict(os.environ, AGENT_USAGE_PROFILE_UNKNOWN='1'):
                self.assertIsNone(CONTEXT.discover_profile(self.home))
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.object(CONTEXT, 'process_environment', return_value={'PI_CODING_AGENT_DIR': ''}):
            self.assertEqual(CONTEXT.discover_profile(self.home, 10), expected)

    def test_ps_process_table_keeps_paths_with_spaces(self):
        output = ' 10 1 ttys001 /bin/zsh\n 11 10 ttys001 /Applications/Pi App/pi\n'
        with patch.object(CONTEXT, '_ps', return_value=output) as ps:
            self.assertEqual(CONTEXT.process_table()[11], (10, 'ttys001', '/Applications/Pi App/pi'))
        ps.assert_called_once_with(['-axo', 'pid=,ppid=,tty=,comm='])

    def test_macos_environment_preserves_assignment_looking_path_values(self):
        data = (int(2).to_bytes(4, sys.byteorder, signed=True) +
                b'/usr/bin/node\0\0pi\0\0HOME=/home/tester\0'
                b'PI_CODING_AGENT_DIR=/profiles/team account=work\0TOKEN=never-print-secret\0')
        with patch.object(CONTEXT.sys, 'platform', 'darwin'), \
                patch.object(CONTEXT, '_macos_process_arguments', return_value=data), \
                patch.object(CONTEXT, '_ps') as ps:
            environment = CONTEXT.process_environment(11)
        self.assertEqual(environment['PI_CODING_AGENT_DIR'], '/profiles/team account=work')
        ps.assert_not_called()

    def test_macos_native_failure_never_falls_back_to_ps_environment(self):
        with patch.object(CONTEXT.sys, 'platform', 'darwin'), \
                patch.object(CONTEXT, '_ps', return_value='pi PI_CODING_AGENT_DIR=/wrong-profile\n') as ps, \
                patch.object(CONTEXT, '_macos_process_arguments', return_value=None):
            self.assertIsNone(CONTEXT.process_environment(11))
        ps.assert_not_called()

    def test_macos_native_environment_handles_node_process_title_empty_argv(self):
        data = (int(2).to_bytes(4, sys.byteorder, signed=True) +
                b'/usr/bin/node\0\0pi\0\0HOME=/home/tester\0'
                b'PI_CODING_AGENT_DIR=/profiles/an agent\0TOKEN=do-not-print\0\0')
        with patch.object(CONTEXT.sys, 'platform', 'darwin'), \
                patch.object(CONTEXT, '_ps', return_value='pi \n'), \
                patch.object(CONTEXT, '_macos_process_arguments', return_value=data) as native:
            self.assertEqual(CONTEXT.process_environment(11)['PI_CODING_AGENT_DIR'], '/profiles/an agent')
        native.assert_called_once_with(11)

    def test_macos_native_environment_rejects_missing_truncated_or_ambiguous_data(self):
        header = int(2).to_bytes(4, sys.byteorder, signed=True) + b'/usr/bin/node\0\0pi\0\0'
        for data in (None, b'', b'bad', header, header + b'HOME=/home/tester',
                     header + b'invalid-environment\0', header + b'HOME=/one\0HOME=/two\0',
                     int(-1).to_bytes(4, sys.byteorder, signed=True) + b'/node\0',
                     int(2).to_bytes(4, sys.byteorder, signed=True) + b'/node\0pi\0'):
            with self.subTest(data=data), patch.object(CONTEXT, '_macos_process_arguments', return_value=data):
                self.assertIsNone(CONTEXT._macos_native_environment(11))

    def test_macos_sysctl_failure_and_oversized_buffer_are_unknown(self):
        import ctypes
        with patch.object(ctypes, 'CDLL', side_effect=OSError):
            self.assertIsNone(CONTEXT._macos_process_arguments(11))
        with patch.object(ctypes, 'CDLL') as library:
            library.return_value.sysctl.return_value = -1
            self.assertIsNone(CONTEXT._macos_process_arguments(11))
        with patch.object(ctypes, 'CDLL') as library:
            def oversized(mib, count, buffer, size, new, length):
                size._obj.value = 32 * 1024 * 1024
                return 0
            library.return_value.sysctl.side_effect = oversized
            self.assertIsNone(CONTEXT._macos_process_arguments(11))
            self.assertEqual(library.return_value.sysctl.call_count, 1)

    def test_linux_environment_uses_nul_delimited_proc_file(self):
        output = b'HOME=/home/tester\0PI_CODING_AGENT_DIR=/profiles/an agent\0TOKEN=secret with spaces\0'
        with patch.object(CONTEXT.sys, 'platform', 'linux'), \
                patch.object(Path, 'read_bytes', autospec=True, return_value=output) as read, \
                patch.object(CONTEXT, '_ps') as ps:
            self.assertEqual(CONTEXT.process_environment(11)['PI_CODING_AGENT_DIR'], '/profiles/an agent')
        self.assertEqual(read.call_args.args[0], Path('/proc/11/environ'))
        ps.assert_not_called()

    def test_linux_permission_failure_is_unknown(self):
        with patch.object(CONTEXT.sys, 'platform', 'linux'), \
                patch.object(Path, 'read_bytes', side_effect=PermissionError):
            self.assertIsNone(CONTEXT.process_environment(11))

    def test_node_pi_cli_detection_on_linux_and_macos(self):
        command = '/usr/bin/node /usr/lib/node_modules/@mariozechner/pi-coding-agent/dist/cli.js'
        with patch.object(CONTEXT.sys, 'platform', 'darwin'), patch.object(CONTEXT, '_ps', return_value=command):
            self.assertTrue(CONTEXT._is_pi(11, '/usr/bin/node'))
        arguments = command.replace(' ', '\0').encode() + b'\0'
        with patch.object(CONTEXT.sys, 'platform', 'linux'), patch.object(Path, 'read_bytes', return_value=arguments):
            self.assertTrue(CONTEXT._is_pi(11, 'node'))
        with patch.object(CONTEXT.sys, 'platform', 'darwin'), patch.object(CONTEXT, '_ps', return_value='node /apps/not-pi.js'):
            self.assertFalse(CONTEXT._is_pi(11, 'node'))
        self.assertFalse(CONTEXT._is_pi(11, 'pipeline'))

    def test_unreadable_node_command_cannot_hide_active_pi(self):
        self.processes[11] = (10, 'ttys001', 'node')
        del self.processes[12]
        with patch.object(CONTEXT, 'process_table', return_value=self.processes), \
                patch.object(CONTEXT, '_is_pi', side_effect=lambda pid, command: None if pid == 11 else False):
            self.assertIsNone(CONTEXT.discover_profile(self.home, 10))


class ContextCacheTests(unittest.TestCase):
    def test_identity_is_canonical_profile_plus_auth_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            first, second = home / 'one agent', home / 'two agent'
            for profile in (first, second):
                profile.mkdir()
                (profile / 'auth.json').write_text('{"access":"never-print-token"}')
            first_cache = CONTEXT.cache_directory(home, first)
            self.assertNotEqual(first_cache, CONTEXT.cache_directory(home, second))
            alias = home / 'alias'
            alias.symlink_to(first, target_is_directory=True)
            self.assertEqual(first_cache, CONTEXT.cache_directory(home, alias))
            (first / 'auth.json').write_text('{"access":"replacement-token"}')
            self.assertNotEqual(first_cache, CONTEXT.cache_directory(home, first))
            self.assertRegex(first_cache.name, r'^[0-9a-f]{64}$')
            self.assertNotIn('never-print-token', str(first_cache))
            self.assertFalse(first_cache.exists())

    def test_supplied_auth_snapshot_is_used_without_rereading_file(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / 'agent'
            profile.mkdir()
            auth = profile / 'auth.json'
            snapshot = b'{"access":"first-account"}\n'
            auth.write_bytes(snapshot)
            original = CONTEXT.cache_directory(home, profile)
            auth.write_bytes(b'{"access":"second-account"}')
            self.assertNotEqual(original, CONTEXT.cache_directory(home, profile))
            with patch.object(Path, 'read_bytes', side_effect=AssertionError('unexpected reread')) as read:
                self.assertEqual(original, CONTEXT.cache_directory(home, profile, auth_contents=snapshot))
                self.assertNotEqual(original, CONTEXT.cache_directory(home, profile, auth_contents=snapshot.rstrip()))
                missing = CONTEXT.cache_directory(home, profile, auth_contents=None)
                empty = CONTEXT.cache_directory(home, profile, auth_contents=b'')
            read.assert_not_called()
            self.assertNotEqual(missing, empty)
            auth.unlink()
            self.assertEqual(missing, CONTEXT.cache_directory(home, profile))
            auth.write_bytes(b'')
            self.assertEqual(empty, CONTEXT.cache_directory(home, profile))

    def test_missing_auth_is_stable_and_unreadable_auth_is_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / '.pi/agent'
            cache = CONTEXT.cache_directory(home, profile)
            self.assertEqual(cache, CONTEXT.cache_directory(home, profile))
            self.assertNotEqual(cache, CONTEXT.cache_directory(home, None))
            with patch.object(Path, 'read_bytes', side_effect=PermissionError):
                self.assertEqual(CONTEXT.cache_directory(home, profile), CONTEXT.cache_directory(home, None))


class ContextWrapperTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.scripts = self.home / 'plugin scripts'
        self.scripts.mkdir()
        shutil.copyfile(ROOT / 'scripts/context.py', self.scripts / 'context.py')
        segment = self.scripts / 'segment.sh'
        segment.write_text('#!' + sys.executable + '\nimport json, os\n'
                           'print(json.dumps({key: os.environ.get(key) for key in '
                           '("PI_CODING_AGENT_DIR", "AGENT_USAGE_CACHE_DIR", "AGENT_USAGE_PROFILE_UNKNOWN", "TOKEN")}))\n')
        segment.chmod(0o755)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        ps = self.bin / 'ps'
        ps.write_text('#!' + sys.executable + '\nimport json, os, sys\n'
                      'data = json.load(open(os.environ["PS_FIXTURE"]))\n'
                      'key = " ".join(sys.argv[1:])\n'
                      'if key not in data: sys.exit(1)\n'
                      'print(data[key])\n')
        ps.chmod(0o755)
        self.first = self.home / 'personal account=work agent'
        self.second = self.home / 'other agent'
        for profile, token in ((self.first, 'first-secret'), (self.second, 'second-secret')):
            profile.mkdir()
            (profile / 'auth.json').write_text(json.dumps({'access': token}))
        self.fixture = self.home / 'processes.json'
        self.processes = {
            '-axo pid=,ppid=,tty=,comm=': '10 1 ttys001 zsh\n11 10 ttys001 pi\n12 11 ttys001 pi\n20 1 ttys002 zsh\n21 20 ttys002 pi',
            'native-11': self.native_arguments(self.first, 'first-secret'),
            'native-12': self.native_arguments('/wrong-subagent', 'nested-secret'),
            'native-21': self.native_arguments(self.second, 'second-secret'),
        }
        self.environment = dict(os.environ, HOME=str(self.home), PATH=str(self.bin) + os.pathsep + os.environ.get('PATH', ''),
                                PS_FIXTURE=str(self.fixture), PI_CODING_AGENT_DIR='/wrong-server-account',
                                AGENT_USAGE_CACHE_DIR='/wrong-server-cache')
        self.environment.pop('TOKEN', None)
        self.environment.pop('AGENT_USAGE_PROFILE_UNKNOWN', None)

    def native_arguments(self, profile, token):
        data = (int(2).to_bytes(4, sys.byteorder, signed=True) + b'/usr/bin/node\0\0pi\0\0' +
                'HOME={}\0PI_CODING_AGENT_DIR={}\0TOKEN={}\0'.format(self.home, profile, token).encode())
        return data.hex()

    def run_wrapper(self, *arguments):
        self.fixture.write_text(json.dumps(self.processes))
        # Exercise the real CLI, process-table capture, native parser and exec on either OS.
        command = ('import importlib.util,json,os,sys; sys.platform="darwin"; sys.argv=sys.argv[1:]; '
                   'spec=importlib.util.spec_from_file_location("context",sys.argv[0]); '
                   'context=importlib.util.module_from_spec(spec); spec.loader.exec_module(context); '
                   'data=json.load(open(os.environ["PS_FIXTURE"])); '
                   'context._macos_process_arguments=lambda pid: bytes.fromhex(data.get("native-"+str(pid),"")); '
                   'sys.exit(context.main())')
        result = subprocess.run([sys.executable, '-c', command, str(self.scripts / 'context.py'), *arguments],
                                env=self.environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        for secret in ('first-secret', 'second-secret', 'nested-secret'):
            self.assertNotIn(secret, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_split_panes_execute_segment_with_separate_profiles_and_caches(self):
        first = json.loads(self.run_wrapper('--pane-pid', '10', '--pane-tty', '/dev/ttys001'))
        second = json.loads(self.run_wrapper('--pane-pid', '20', '--pane-tty', '/dev/ttys002'))
        for output, profile in ((first, self.first), (second, self.second)):
            self.assertEqual(output['PI_CODING_AGENT_DIR'], str(profile.resolve()))
            self.assertEqual(output['AGENT_USAGE_CACHE_DIR'], str(CONTEXT.cache_directory(self.home, profile)))
            self.assertIsNone(output['AGENT_USAGE_PROFILE_UNKNOWN'])
            self.assertIsNone(output['TOKEN'])
        self.assertNotEqual(first['AGENT_USAGE_CACHE_DIR'], second['AGENT_USAGE_CACHE_DIR'])

    def test_failed_active_environment_executes_unknown_not_server_account(self):
        del self.processes['native-11']
        output = json.loads(self.run_wrapper('--pane-pid', '10', '--pane-tty', '/dev/ttys001'))
        self.assertEqual(output['PI_CODING_AGENT_DIR'], '')
        self.assertEqual(output['AGENT_USAGE_PROFILE_UNKNOWN'], '1')
        self.assertEqual(output['AGENT_USAGE_CACHE_DIR'], str(CONTEXT.cache_directory(self.home, None)))

    def test_no_running_pi_uses_default(self):
        self.processes['-axo pid=,ppid=,tty=,comm='] = '10 1 ttys001 zsh\n20 1 ttys002 pi'
        output = json.loads(self.run_wrapper('--pane-pid', '10', '--pane-tty', '/dev/ttys001'))
        self.assertEqual(output['PI_CODING_AGENT_DIR'], str(self.home / '.pi/agent'))

    def test_standalone_and_cache_dir_cli_honor_selected_profile(self):
        self.environment['PI_CODING_AGENT_DIR'] = str(self.second)
        output = json.loads(self.run_wrapper())
        self.assertEqual(output['PI_CODING_AGENT_DIR'], str(self.second.resolve()))
        self.assertEqual(self.run_wrapper('--cache-dir'), output['AGENT_USAGE_CACHE_DIR'])
        self.environment['AGENT_USAGE_PROFILE_UNKNOWN'] = '1'
        self.assertEqual(self.run_wrapper('--cache-dir'), str(CONTEXT.cache_directory(self.home, None)))

    def test_same_profile_account_switch_changes_wrapper_cache(self):
        before = json.loads(self.run_wrapper('--pane-pid', '10'))
        (self.first / 'auth.json').write_text('{"access":"switched-account"}')
        after = json.loads(self.run_wrapper('--pane-pid', '10'))
        self.assertNotEqual(before['AGENT_USAGE_CACHE_DIR'], after['AGENT_USAGE_CACHE_DIR'])


if __name__ == '__main__':
    unittest.main()
