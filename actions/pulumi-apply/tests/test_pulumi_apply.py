import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'pulumi_apply.py'


class ApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = os.environ | {
            'PATH': f'{self.root}{os.pathsep}{os.environ["PATH"]}',
            'RUNNER_TEMP': str(self.root), 'GITHUB_OUTPUT': str(self.root / 'outputs'),
            'PULUMI_APPLY_STACK': 'org/project/stack',
            'PULUMI_APPLY_REFRESH_MODE': 'none', 'PULUMI_APPLY_TARGETS': '',
            'DIGEST': json.dumps({'steps': [{'op': 'update'}]}),
            'FAIL_COMMAND': '', 'FAIL_STATUS': '42',
            'STACK_OUTPUTS': json.dumps({'endpoint': 'https://example.invalid', 'secret': '[secret]'}),
        }
        cli = self.root / 'pulumi'
        cli.write_text(f'''#!{sys.executable}
import json, os, signal, sys
from pathlib import Path
with Path('calls').open('a') as stream:
    stream.write(json.dumps(sys.argv[1:]) + '\\n')
print('::warning::literal provider output', file=sys.stderr)
if sys.argv[1] == 'preview': print(os.environ['DIGEST'])
if sys.argv[1:3] == ['stack', 'output']: print(os.environ['STACK_OUTPUTS'])
if sys.argv[1] == os.environ['FAIL_COMMAND']:
    status = int(os.environ['FAIL_STATUS'])
    if status < 0: os.kill(os.getpid(), -status)
    sys.exit(status)
''')
        cli.chmod(0o755)

    def execute(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(SCRIPT)], cwd=self.root,
                              env=self.env | env, capture_output=True, text=True, timeout=10)

    def calls(self) -> list[list[str]]:
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def outputs(self) -> dict[str, str]:
        return dict(line.split('=', 1) for line in (self.root / 'outputs').read_text().splitlines())

    def test_each_refresh_mode_then_preview_and_apply(self) -> None:
        for mode in ('none', 'stack', 'targetted'):
            with self.subTest(mode=mode):
                (self.root / 'calls').unlink(missing_ok=True)
                targets = ['urn:pulumi:stack::project::type::one', 'urn:pulumi:stack::project::type::two']
                result = self.execute(PULUMI_APPLY_REFRESH_MODE=mode,
                                      PULUMI_APPLY_TARGETS='\n'.join(targets) if mode == 'targetted' else '')
                self.assertEqual(0, result.returncode, result.stderr)
                calls = self.calls()
                self.assertEqual(['preview', 'up', 'stack'] if mode == 'none' else ['refresh', 'preview', 'up', 'stack'],
                                 [call[0] for call in calls])
                if mode != 'none':
                    self.assertEqual(targets if mode == 'targetted' else [],
                                     [arg.split('=', 1)[1] for arg in calls[0] if arg.startswith('--target=')])
                for call in calls:
                    self.assertIn('--stack=org/project/stack', call)
                self.assertIn('--refresh=false', calls[-3])
                self.assertIn('--refresh=false', calls[-2])
                self.assertIn('--skip-preview', calls[-2])
                self.assertIn('--suppress-outputs', calls[-2])
                self.assertEqual(['stack', 'output'], calls[-1][:2])
                self.assertNotIn('--show-secrets', calls[-1])
                self.assertEqual(json.loads(self.env['STACK_OUTPUTS']),
                                 json.loads(self.outputs()['stack-outputs']))
                self.assertEqual('true', self.outputs()['applied'])
                self.assertTrue(Path(self.outputs()['digest-path']).exists())

    def test_no_changes_skips_apply(self) -> None:
        result = self.execute(DIGEST=json.dumps({'steps': [{'op': op} for op in ('same', 'read', 'refresh')]}))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(['preview', 'stack'], [call[0] for call in self.calls()])
        self.assertEqual(json.loads(self.env['STACK_OUTPUTS']), json.loads(self.outputs()['stack-outputs']))
        self.assertEqual('false', self.outputs()['changes'])
        self.assertEqual('false', self.outputs()['applied'])

    def test_invalid_inputs_do_not_invoke_pulumi(self) -> None:
        for overrides in ({'PULUMI_APPLY_STACK': ' '}, {'PULUMI_APPLY_REFRESH_MODE': 'invalid'},
                          {'PULUMI_APPLY_REFRESH_MODE': 'targetted'},
                          {'PULUMI_APPLY_TARGETS': 'urn:pulumi:a'},
                          {'PULUMI_APPLY_REFRESH_MODE': 'targetted', 'PULUMI_APPLY_TARGETS': '--help'}):
            with self.subTest(overrides=overrides):
                self.assertNotEqual(0, self.execute(**overrides).returncode)
                self.assertEqual([], self.calls())

    def test_failure_stops_sequence_and_preserves_status(self) -> None:
        for command, expected in [('refresh', ['refresh']), ('preview', ['refresh', 'preview']),
                                  ('up', ['refresh', 'preview', 'up'])]:
            with self.subTest(command=command):
                (self.root / 'calls').unlink(missing_ok=True)
                result = self.execute(PULUMI_APPLY_REFRESH_MODE='stack', FAIL_COMMAND=command)
                self.assertEqual(42, result.returncode, result.stderr)
                self.assertEqual(expected, [call[0] for call in self.calls()])
                self.assertEqual('false', self.outputs()['applied'])
                self.assertNotIn('stack-outputs', self.outputs())

    def test_invalid_digest_never_applies(self) -> None:
        for digest in ('not json', '{}', '{"steps":null}', '{"steps":[{}]}'):
            with self.subTest(digest=digest):
                (self.root / 'calls').unlink(missing_ok=True)
                self.assertNotEqual(0, self.execute(DIGEST=digest).returncode)
                self.assertEqual(['preview'], [call[0] for call in self.calls()])

    def test_stack_outputs_preserve_nested_and_multiline_values_without_new_output_lines(self) -> None:
        values = {'nested': {'enabled': True, 'count': 2}, 'message': 'first\nsecond\n',
                  'literal': '::warning::not a command', 'secret': '[secret]'}
        result = self.execute(STACK_OUTPUTS=json.dumps(values, indent=2))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(values, json.loads(self.outputs()['stack-outputs']))
        self.assertEqual({'applied', 'changes', 'digest-path', 'stack-outputs'}, set(self.outputs()))
        self.assertNotIn('--show-secrets', self.calls()[-1])
        self.assertNotIn('::warning::not a command', result.stdout + result.stderr)

    def test_stack_output_failure_fails_after_update_or_no_changes(self) -> None:
        for operation in ('update', 'same'):
            with self.subTest(operation=operation):
                (self.root / 'calls').unlink(missing_ok=True)
                (self.root / 'outputs').unlink(missing_ok=True)
                result = self.execute(DIGEST=json.dumps({'steps': [{'op': operation}]}), FAIL_COMMAND='stack')
                self.assertEqual(42, result.returncode, result.stderr)
                self.assertEqual(['preview', 'up', 'stack'] if operation == 'update' else ['preview', 'stack'],
                                 [call[0] for call in self.calls()])
                self.assertEqual('true' if operation == 'update' else 'false', self.outputs()['applied'])
                self.assertNotIn('stack-outputs', self.outputs())

    def test_stack_output_response_must_be_a_json_object(self) -> None:
        for response in ('invalid', '[]', 'null', '"text"', '42'):
            with self.subTest(response=response):
                (self.root / 'outputs').unlink(missing_ok=True)
                result = self.execute(STACK_OUTPUTS=response)
                self.assertNotEqual(0, result.returncode)
                self.assertNotIn('stack-outputs', self.outputs())

    def test_signal_status(self) -> None:
        self.assertEqual(143, self.execute(FAIL_COMMAND='up', FAIL_STATUS='-15').returncode)

    def test_provider_output_is_inside_command_suppression(self) -> None:
        result = subprocess.run([sys.executable, str(SCRIPT)], cwd=self.root, env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=10)
        lines = result.stdout.splitlines()
        token = lines[0].removeprefix('::stop-commands::')
        self.assertEqual(f'::{token}::', lines[-1])
        self.assertIn('::warning::literal provider output', lines[1:-1])


if __name__ == '__main__':
    unittest.main()
