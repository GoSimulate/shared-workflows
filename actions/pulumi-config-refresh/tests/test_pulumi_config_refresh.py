import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'pulumi_config_refresh.py'


class ConfigRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = os.environ | {
            'PATH': f'{self.root}{os.pathsep}{os.environ["PATH"]}',
            'RUNNER_TEMP': str(self.root), 'PULUMI_CONFIG_REFRESH_STACK': 'org/project/stack',
            'PULUMI_CONFIG_REFRESH_KEYS': 'project:image',
            'PULUMI_CONFIG_REFRESH_OPTIONAL_KEYS': 'project:worker',
            'RECORDED': json.dumps({'project:image': {'value': 'deployed', 'secret': False}}),
            'FAIL_OPERATION': '',
        }
        self.local = self.root / 'local.json'
        self.local.write_text(json.dumps({'project:image': {'value': 'candidate', 'secret': False},
                                         'project:unrelated': {'value': 'proposed', 'secret': False}}))
        cli = self.root / 'pulumi'
        cli.write_text(f'''#!{sys.executable}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
operation = 'refresh' if args[:2] == ['config', 'refresh'] else 'set' if args[:2] == ['config', 'set'] else 'read'
with Path('calls').open('a') as stream: stream.write(json.dumps(args) + '\\n')
if operation == os.environ['FAIL_OPERATION']:
    print('secret-value ::warning::provider diagnostic', file=sys.stderr)
    sys.exit(42)
if operation == 'refresh':
    destination = next(arg.split('=', 1)[1] for arg in args if arg.startswith('--config-file='))
    Path(destination).write_text('recorded configuration')
elif operation == 'read': print(os.environ['RECORDED'])
else:
    path = Path('local.json'); values = json.loads(path.read_text())
    values[args[-1]] = {{'value': sys.stdin.read(), 'secret': '--secret' in args}}
    path.write_text(json.dumps(values))
''')
        cli.chmod(0o755)

    def execute(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(SCRIPT)], cwd=self.root, env=self.env | env,
                              capture_output=True, text=True, timeout=10)

    def calls(self) -> list[list[str]]:
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_selected_values_restore_without_replacing_other_proposed_configuration(self) -> None:
        result = self.execute(RECORDED=json.dumps({
            'project:image': {'value': 'deployed', 'secret': False},
            'project:worker': {'value': 'worker', 'secret': False},
            'project:unrelated': {'value': 'old', 'secret': False},
        }))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({
            'project:image': {'value': 'deployed', 'secret': False},
            'project:worker': {'value': 'worker', 'secret': False},
            'project:unrelated': {'value': 'proposed', 'secret': False},
        }, json.loads(self.local.read_text()))
        config_file = next(arg.split('=', 1)[1] for arg in self.calls()[0] if arg.startswith('--config-file='))
        self.assertFalse(Path(config_file).exists())

    def test_missing_optional_value_preserves_checkout_value(self) -> None:
        local = json.loads(self.local.read_text())
        local['project:worker'] = {'value': 'proposed-worker', 'secret': False}
        self.local.write_text(json.dumps(local))
        self.assertEqual(0, self.execute().returncode)
        local['project:image']['value'] = 'deployed'
        self.assertEqual(local, json.loads(self.local.read_text()))

    def test_missing_required_value_fails_before_any_local_changes(self) -> None:
        original = self.local.read_text()
        result = self.execute(PULUMI_CONFIG_REFRESH_KEYS='project:image\nproject:missing')
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(original, self.local.read_text())
        self.assertEqual(2, len(self.calls()))

    def test_secret_and_multiline_values_preserve_metadata_and_exact_content(self) -> None:
        value = 'secret-value\nsecond line\n'
        result = self.execute(RECORDED=json.dumps({'project:image': {'value': value, 'secret': True}}))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'value': value, 'secret': True}, json.loads(self.local.read_text())['project:image'])
        self.assertNotIn(value, result.stdout + result.stderr)
        self.assertNotIn(value, json.dumps(self.calls()))
        self.assertIn('--raw', self.calls()[-1])

    def test_invalid_selection_fails_without_invoking_pulumi(self) -> None:
        for overrides in ({'PULUMI_CONFIG_REFRESH_STACK': ' '}, {'PULUMI_CONFIG_REFRESH_KEYS': '' , 'PULUMI_CONFIG_REFRESH_OPTIONAL_KEYS': ''},
                          {'PULUMI_CONFIG_REFRESH_KEYS': 'image'}, {'PULUMI_CONFIG_REFRESH_KEYS': 'project:im age'},
                          {'PULUMI_CONFIG_REFRESH_KEYS': 'project:worker'},
                          {'PULUMI_CONFIG_REFRESH_KEYS': 'project:image\nproject:image'}):
            with self.subTest(overrides=overrides):
                self.assertNotEqual(0, self.execute(**overrides).returncode)
                self.assertEqual([], self.calls())

    def test_invalid_recorded_values_fail_before_changing_checkout(self) -> None:
        original = self.local.read_text()
        for recorded in ('not-json-secret-value', '[]', '{}', '{"project:image":{"value":1,"secret":false}}',
                         '{"project:image":{"value":"secret-value","secret":"true"}}',
                         '{"project:image":{"value":"{}","secret":false,"objectValue":{}}}'):
            with self.subTest(recorded=recorded):
                result = self.execute(RECORDED=recorded)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual(original, self.local.read_text())
                self.assertNotIn('secret-value', result.stdout + result.stderr)

    def test_cli_failure_stops_sequence_without_disclosing_diagnostics(self) -> None:
        for operation, expected_calls in (('refresh', 1), ('read', 2), ('set', 3)):
            with self.subTest(operation=operation):
                (self.root / 'calls').unlink(missing_ok=True)
                result = self.execute(FAIL_OPERATION=operation)
                self.assertEqual(42, result.returncode)
                self.assertEqual(expected_calls, len(self.calls()))
                self.assertNotIn('secret-value', result.stdout + result.stderr)
                self.assertNotIn('::warning::', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
