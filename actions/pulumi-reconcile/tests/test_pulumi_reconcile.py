import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'pulumi_reconcile.py'


class ReconcileTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = os.environ | {
            'PATH': f'{self.root}{os.pathsep}{os.environ["PATH"]}',
            'PULUMI_RECONCILE_STACK': 'org/project/stack',
            'PULUMI_RECONCILE_CONFIG': 'project:image: restored',
            'PULUMI_RECONCILE_REFRESH_MODE': 'stack', 'PULUMI_RECONCILE_TARGETS': '',
            'FAIL_OPERATION': '',
        }
        (self.root / 'local.json').write_text(json.dumps({'project:image': {'value': 'candidate', 'secret': False}}))
        cli = self.root / 'pulumi'
        cli.write_text(f'''#!{sys.executable}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
operation = 'set' if args[:2] == ['config', 'set'] else args[0]
with Path('calls').open('a') as stream: stream.write(json.dumps(args) + '\\n')
if operation == os.environ['FAIL_OPERATION']:
    print('secret-value ::warning::provider diagnostic', file=sys.stderr)
    sys.exit(42)
if operation == 'set':
    path = Path('local.json'); values = json.loads(path.read_text())
    values[args[-1]] = {{'value': sys.stdin.read(), 'secret': '--secret' in args}}
    path.write_text(json.dumps(values))
elif operation == 'refresh': Path('recorded.json').write_text(Path('local.json').read_text())
else: sys.exit(99)
''')
        cli.chmod(0o755)

    def execute(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(SCRIPT)], cwd=self.root, env=self.env | env,
                              capture_output=True, text=True, timeout=10)

    def calls(self) -> list[list[str]]:
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_configuration_is_restored_before_refresh_records_it(self) -> None:
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'project:image': {'value': 'restored', 'secret': False}},
                         json.loads((self.root / 'recorded.json').read_text()))
        self.assertEqual(['config', 'refresh'], [call[0] for call in self.calls()])
        self.assertTrue(all('--stack=org/project/stack' in call for call in self.calls()))

    def test_targetted_mode_limits_resource_refresh(self) -> None:
        targets = ['urn:pulumi:stack::project::type::one', 'urn:pulumi:stack::project::type::two']
        result = self.execute(PULUMI_RECONCILE_REFRESH_MODE='targetted', PULUMI_RECONCILE_TARGETS='\n'.join(targets))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(targets, [argument.split('=', 1)[1] for argument in self.calls()[-1] if argument.startswith('--target=')])

    def test_empty_configuration_refreshes_without_setting_values(self) -> None:
        result = self.execute(PULUMI_RECONCILE_CONFIG='{}')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(['refresh'], [call[0] for call in self.calls()])

    def test_secret_and_multiline_values_use_stdin_and_preserve_metadata(self) -> None:
        value = 'secret-value\nsecond line\n'
        result = self.execute(PULUMI_RECONCILE_CONFIG=json.dumps({'project:image': {'value': value, 'secret': True}}))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'project:image': {'value': value, 'secret': True}}, json.loads((self.root / 'recorded.json').read_text()))
        self.assertNotIn(value, result.stdout + result.stderr)
        self.assertNotIn(value, json.dumps(self.calls()))
        self.assertIn('--raw', self.calls()[0])

    def test_invalid_inputs_fail_before_invoking_pulumi(self) -> None:
        overrides = [
            {'PULUMI_RECONCILE_STACK': ' '}, {'PULUMI_RECONCILE_REFRESH_MODE': 'none'},
            {'PULUMI_RECONCILE_REFRESH_MODE': 'targetted'}, {'PULUMI_RECONCILE_TARGETS': 'urn:pulumi:a'},
            {'PULUMI_RECONCILE_REFRESH_MODE': 'targetted', 'PULUMI_RECONCILE_TARGETS': '--help'},
        ]
        invalid_config = ['[]', 'secret-value: [', 'image: value', 'project:image: 1',
                          'project:image: true', 'project:image: {value: secret-value}',
                          'project:image: {value: secret-value, secret: 1}',
                          'project:image: {value: secret-value, secret: true, other: false}',
                          'project:image: first\nproject:image: second', '[]: secret-value']
        overrides.extend({'PULUMI_RECONCILE_CONFIG': config} for config in invalid_config)
        for values in overrides:
            with self.subTest(values=values):
                result = self.execute(**values)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual([], self.calls())
                self.assertNotIn('secret-value', result.stdout + result.stderr)

    def test_command_failure_stops_reconciliation_without_disclosing_diagnostics(self) -> None:
        for operation, expected_calls in (('set', ['config']), ('refresh', ['config', 'refresh'])):
            with self.subTest(operation=operation):
                (self.root / 'calls').unlink(missing_ok=True)
                result = self.execute(FAIL_OPERATION=operation)
                self.assertEqual(42, result.returncode)
                self.assertEqual(expected_calls, [call[0] for call in self.calls()])
                self.assertFalse((self.root / 'recorded.json').exists())
                self.assertNotIn('secret-value', result.stdout + result.stderr)
                self.assertNotIn('::warning::', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
