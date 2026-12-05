import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ACTION = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('migration', ACTION / 'migrate.py')
assert SPEC and SPEC.loader
migration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migration)


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / 'project with spaces'
        self.project.mkdir()
        (self.project / 'migrations.csproj').touch()
        (self.root / 'migration output.dll').touch()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        stub = (ACTION / 'tests/tool_stub.py').read_text()
        for name in ('dotnet', 'aws', 'curl', 'sudo', 'session-manager-plugin'):
            path = self.bin / name
            path.write_text(f'#!{sys.executable}\n' + stub)
            path.chmod(0o755)
        self.environment = os.environ | {
            'PATH': f'{self.bin}:{os.environ["PATH"]}', 'TEST_ROOT': str(self.root),
            'TMPDIR': str(self.root),
        } | {'MIGRATION_' + key.upper().replace('-', '_'): value for key, value in {
            'project': str(self.project), 'configuration': 'Release', 'processor': 'PostgreSQL',
            'aws-region': 'eu-west-1', 'allowed-account-ids': '123456789012',
            'migration-role-arn': 'arn:aws:iam::123456789012:role/migrate',
            'restore-role-arn': 'arn:aws:iam::123456789012:role/deploy',
            'relay-instance-id': 'i-123abc', 'tunnel-document': 'database-tunnel',
            'database-host': 'database.example.rds.amazonaws.com', 'database-port': '5432',
            'database-name': 'jobs;with"quotes', 'database-user': 'migration user',
        }.items()}

    def execute(self, phase: str = 'migrate', **environment: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(ACTION / 'migrate.py'), phase],
                              env=self.environment | environment, capture_output=True, text=True, timeout=10)

    def calls(self) -> list[list[str]]:
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def assert_clean(self) -> None:
        self.assertFalse((self.root / 'hosts').exists())
        self.assertFalse(list(self.root.glob('fluent-migrations-*')))
        self.assertIn(['aws', 'ssm', 'terminate-session', '--session-id', 'fixture-session'], self.calls())
        pid = self.root / 'tunnel-pid'
        if pid.exists():
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid.read_text()), 0)

    def test_build_and_resolve_directory_project(self) -> None:
        result = self.execute('prepare')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([
            ['dotnet', 'tool', 'restore'],
            ['dotnet', 'build', str(self.project / 'migrations.csproj'), '--configuration', 'Release'],
        ], self.calls())

    def test_installs_plugin_when_missing(self) -> None:
        with patch.dict(os.environ, self.environment), patch.object(migration.shutil, 'which', return_value=None):
            migration.prepare(migration.inputs())
        self.assertEqual(['sudo', 'dpkg', '-i'], self.calls()[-1][:3])
        self.assertFalse(list(self.root.glob('fluent-plugin-*')))

    def test_migrates_with_tls_original_hostname_and_escaped_credentials(self) -> None:
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        calls = self.calls()
        self.assertEqual(['dotnet', 'msbuild'], calls[0][:2])
        command = next(call for call in calls if call[:4] == ['dotnet', 'tool', 'run', 'dotnet-fm'])
        self.assertEqual(str(self.root / 'migration output.dll'), command[command.index('--assembly') + 1])
        connection = command[command.index('--connection') + 1]
        self.assertIn('Host="database.example.rds.amazonaws.com"', connection)
        self.assertIn('SSL Mode="VerifyFull"', connection)
        self.assertIn('Password="secret-token;with""quotes"', connection)
        self.assertIn('Database="jobs;with""quotes"', connection)
        self.assertNotIn('Port="5432"', connection)
        self.assertIn(['aws', 'rds', 'generate-db-auth-token', '--hostname',
                       'database.example.rds.amazonaws.com', '--port', '5432', '--username', 'migration user'], calls)
        self.assertTrue(all(line.startswith('::add-mask::') for line in result.stdout.splitlines()))
        self.assert_clean()

    def test_migration_failure_hides_tool_output_and_cleans_up(self) -> None:
        result = self.execute(TEST_FAILURE='migration')
        self.assertEqual(1, result.returncode)
        self.assertIn('exit code 19', result.stderr)
        self.assertNotIn('secret-token', result.stderr)
        self.assert_clean()

    def test_tunnel_failure_does_not_run_migrations(self) -> None:
        result = self.execute(TEST_FAILURE='tunnel')
        self.assertEqual(1, result.returncode)
        self.assertFalse((self.root / 'migration-started').exists())
        self.assert_clean()

    def test_cancellation_kills_migration_and_tunnel_and_cleans_hosts(self) -> None:
        with subprocess.Popen([sys.executable, str(ACTION / 'migrate.py'), 'migrate'],
                              env=self.environment | {'TEST_CANCEL': 'true'},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            deadline = time.monotonic() + 5
            while not (self.root / 'migration-started').exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue((self.root / 'migration-started').exists())
            process.send_signal(signal.SIGTERM)
            _, errors = process.communicate(timeout=5)
            self.assertEqual(130, process.returncode, errors)
        self.assert_clean()

    def test_five_minute_timeout_fails_and_cleans_up(self) -> None:
        # Accelerate the production alarm without adding a public timeout input.
        code = (
            "import runpy, signal, sys; "
            "signal.alarm = lambda seconds: signal.setitimer(signal.ITIMER_REAL, 0.5 if seconds else 0); "
            "sys.argv = [sys.argv[1], 'migrate']; runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        result = subprocess.run([sys.executable, '-c', code, str(ACTION / 'migrate.py')],
                                env=self.environment | {'TEST_CANCEL': 'true'},
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(1, result.returncode)
        self.assertIn('exceeded five minutes', result.stderr)
        self.assert_clean()

    def test_explicit_project_and_relative_target_path(self) -> None:
        (self.project / 'custom.dll').touch()
        result = self.execute(MIGRATION_PROJECT=str(self.project / 'migrations.csproj'),
                              MIGRATION_CONFIGURATION='Debug', TEST_ASSEMBLY='custom.dll')
        self.assertEqual(0, result.returncode, result.stderr)
        command = next(call for call in self.calls() if call[:4] == ['dotnet', 'tool', 'run', 'dotnet-fm'])
        self.assertEqual(str(self.project / 'custom.dll'), command[command.index('--assembly') + 1])
        self.assertIn('-property:Configuration=Debug', self.calls()[0])
        self.assert_clean()

    def test_socket_without_session_id_is_not_ready(self) -> None:
        log = self.root / 'tunnel.log'
        log.touch()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            with subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)']) as process:
                try:
                    with self.assertRaisesRegex(migration.MigrationError, 'did not become ready'):
                        migration.wait_for_tunnel(process, log, listener.getsockname()[1], timeout=0.1)
                finally:
                    process.terminate()
                    process.wait()

    def test_rejects_bad_inputs_before_external_commands(self) -> None:
        for name, value in [('DATABASE_HOST', 'db\n127.0.0.1 evil'), ('DATABASE_PORT', '65536'),
                            ('DATABASE_HOST', 'db;evil'), ('PROCESSOR', 'SqlServer'),
                            ('RESTORE_ROLE_ARN', 'arn:aws:iam::999999999999:role/deploy'),
                            ('PROJECT', '--help')]:
            with self.subTest(name=name):
                result = self.execute('prepare', **{'MIGRATION_' + name: value})
                self.assertEqual(1, result.returncode)
                self.assertEqual([], self.calls())

    def test_rejects_ambiguous_directory_and_missing_target(self) -> None:
        (self.project / 'other.csproj').touch()
        self.assertEqual(1, self.execute('prepare').returncode)
        self.assertEqual([], self.calls())
        (self.project / 'other.csproj').unlink()
        self.assertEqual(1, self.execute(TEST_ASSEMBLY=str(self.root / 'absent.dll')).returncode)
        self.assertEqual(1, len(self.calls()))

    def test_session_id_without_listening_socket_is_not_ready(self) -> None:
        log = self.root / 'tunnel.log'
        log.write_text('SessionId: fixture-session')
        with socket.socket() as reserved:
            reserved.bind(('127.0.0.1', 0))
            with subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)']) as process:
                try:
                    with self.assertRaisesRegex(migration.MigrationError, 'did not become ready'):
                        migration.wait_for_tunnel(process, log, reserved.getsockname()[1], timeout=0.1)
                finally:
                    process.terminate()
                    process.wait()

    def test_credential_steps_always_restore_with_account_guard_and_unset(self) -> None:
        action = (ACTION / 'action.yml').read_text()
        assume, restore = action.split('    - name: Assume migration role\n')[1].split('    - name: Restore caller role\n')
        self.assertIn('role-duration-seconds: 1800', assume)
        self.assertIn('if: ${{ always() }}', restore)
        self.assertIn('role-duration-seconds: 3600', restore)
        for step, role in ((assume, 'migration'), (restore, 'restore')):
            self.assertIn('role-to-assume: ${{ inputs.' + role + '-role-arn }}', step)
            self.assertIn('allowed-account-ids: ${{ inputs.allowed-account-ids }}', step)
            self.assertIn('unset-current-credentials: true', step)
        self.assertNotIn('\noutputs:', action)
