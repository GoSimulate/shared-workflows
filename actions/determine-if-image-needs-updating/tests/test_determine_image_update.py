import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'determine_image_update.py'
DEPLOYED = 'sha256:' + 'a' * 64
CANDIDATE = 'sha256:' + 'b' * 64


class ImageUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.git_cli = shutil.which('git')
        self.git('init')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')
        self.base = self.commit('src/app.py', 'production')
        self.current = self.base
        self.responses: dict[str, object] = {}
        self.env = os.environ | {
            'PATH': f'{self.bin}{os.pathsep}{os.environ["PATH"]}',
            'IMAGE_UPDATE_REPOSITORY': 'example/image', 'IMAGE_UPDATE_AWS_REGION': 'eu-west-1',
            'IMAGE_UPDATE_DEPLOYED_DIGEST': DEPLOYED, 'IMAGE_UPDATE_SOURCE_PATHS': 'src/',
            'GITHUB_OUTPUT': str(self.root / 'outputs'), 'RESPONSES': str(self.root / 'responses.json'),
            'AWS_CALLS': str(self.root / 'calls'), 'FAIL_GIT': '', 'REAL_GIT': str(self.git_cli),
        }
        aws = self.bin / 'aws'
        aws.write_text(f'''#!{sys.executable}
import json, os, sys
from pathlib import Path
image_id = sys.argv[sys.argv.index('--image-ids') + 1]
with Path(os.environ['AWS_CALLS']).open('a') as stream: stream.write(image_id + '\\n')
response = json.loads(Path(os.environ['RESPONSES']).read_text()).get(image_id)
if response is None:
    print('An error occurred (ImageNotFoundException) when calling DescribeImages', file=sys.stderr)
    sys.exit(254)
if 'failure' in response:
    print(response['failure'], file=sys.stderr)
    sys.exit(response.get('status', 42))
print(response['raw'] if 'raw' in response else json.dumps(response))
''')
        aws.chmod(0o755)
        git = self.bin / 'git'
        git.write_text(f'''#!{sys.executable}
import os, sys
if sys.argv[1] == os.environ['FAIL_GIT']: sys.exit(42)
os.execv(os.environ['REAL_GIT'], [os.environ['REAL_GIT'], *sys.argv[1:]])
''')
        git.chmod(0o755)
        self.image(f'imageDigest={DEPLOYED}', DEPLOYED, [self.base])

    def git(self, *arguments: str) -> str:
        return subprocess.check_output([str(self.git_cli), *arguments], cwd=self.repo,
                                       stderr=subprocess.DEVNULL, text=True).strip()

    def commit(self, path: str, content: str) -> str:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        self.git('add', '.')
        self.git('commit', '-m', 'change')
        return self.git('rev-parse', 'HEAD')

    def image(self, image_id: str, digest: str, tags: list[str]) -> None:
        self.responses[image_id] = {'imageDetails': [{'imageDigest': digest, 'imageTags': tags}]}

    def execute(self, **environment: str) -> subprocess.CompletedProcess[str]:
        (self.root / 'responses.json').write_text(json.dumps(self.responses))
        (self.root / 'outputs').unlink(missing_ok=True)
        (self.root / 'calls').unlink(missing_ok=True)
        return subprocess.run([sys.executable, str(SCRIPT)], cwd=self.repo,
                              env=self.env | {'IMAGE_UPDATE_COMMIT': self.current} | environment,
                              capture_output=True, text=True, timeout=10)

    def outputs(self) -> dict[str, str]:
        path = self.root / 'outputs'
        return dict(line.split('=', 1) for line in path.read_text().splitlines()) if path.exists() else {}

    def test_unchanged_source_reuses_deployed_digest_without_candidate_lookup(self) -> None:
        self.current = self.commit('README.md', 'documentation')
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'digest': DEPLOYED, 'build-required': 'false'}, self.outputs())
        self.assertEqual([f'imageDigest={DEPLOYED}'], (self.root / 'calls').read_text().splitlines())

    def test_changed_source_requests_build(self) -> None:
        self.current = self.commit('src/app.py', 'changed')
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'digest': '', 'build-required': 'true'}, self.outputs())

    def test_failed_deployment_changes_are_included_after_infrastructure_only_commit(self) -> None:
        failed = self.commit('src/app.py', 'failed deployment contains this change')
        self.current = self.commit('infra/config.yaml', 'new infrastructure')
        self.assertEqual('', self.git('diff', '--name-only', failed, self.current, '--', 'src/'))
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'digest': '', 'build-required': 'true'}, self.outputs())

    def test_changed_source_reuses_existing_exact_commit_image_on_rerun(self) -> None:
        self.current = self.commit('src/app.py', 'changed')
        self.image(f'imageTag={self.current}', CANDIDATE, [self.current])
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'digest': CANDIDATE, 'build-required': 'false'}, self.outputs())

    def test_absent_deployed_digest_builds_or_reuses_exact_commit_image(self) -> None:
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    self.image(f'imageTag={self.current}', CANDIDATE, [self.current])
                result = self.execute(IMAGE_UPDATE_DEPLOYED_DIGEST='')
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual({'digest': CANDIDATE if existing else '',
                                  'build-required': 'false' if existing else 'true'}, self.outputs())

    def test_older_checkout_fails_even_when_exact_commit_image_exists(self) -> None:
        newer = self.commit('src/app.py', 'new production')
        self.image(f'imageDigest={DEPLOYED}', DEPLOYED, [newer])
        self.image(f'imageTag={self.current}', CANDIDATE, [self.current])
        result = self.execute()
        self.assertNotEqual(0, result.returncode)
        self.assertIn('older than the deployed image', result.stderr)
        self.assertEqual({}, self.outputs())
        self.assertEqual([f'imageDigest={DEPLOYED}'], (self.root / 'calls').read_text().splitlines())

    def test_all_commit_tags_are_checked_before_reusing_deployed_image(self) -> None:
        newer = self.commit('src/app.py', 'newer source')
        self.image(f'imageDigest={DEPLOYED}', DEPLOYED, [self.base, newer, 'latest'])
        result = self.execute()
        self.assertNotEqual(0, result.returncode)
        self.assertEqual({}, self.outputs())

    def test_deployed_image_without_commit_tags_does_not_prove_source_unchanged(self) -> None:
        self.image(f'imageDigest={DEPLOYED}', DEPLOYED, ['latest'])
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'digest': '', 'build-required': 'true'}, self.outputs())

    def test_unrelated_commit_tag_does_not_reuse_deployed_image(self) -> None:
        self.git('checkout', '--orphan', 'unrelated')
        self.git('rm', '-rf', '.')
        unrelated = self.commit('src/app.py', 'unrelated')
        self.git('checkout', '--detach', self.base)
        self.image(f'imageDigest={DEPLOYED}', DEPLOYED, [unrelated])
        result = self.execute()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'digest': '', 'build-required': 'true'}, self.outputs())

    def test_missing_commit_history_fails_instead_of_assuming_no_changes(self) -> None:
        self.image(f'imageDigest={DEPLOYED}', DEPLOYED, ['f' * 40])
        self.assertNotEqual(0, self.execute().returncode)
        self.assertEqual({}, self.outputs())

    def test_shallow_checkout_fails(self) -> None:
        (self.repo / '.git' / 'shallow').write_text(self.base + '\n')
        result = self.execute()
        self.assertNotEqual(0, result.returncode)
        self.assertIn('full Git history', result.stderr)
        self.assertEqual({}, self.outputs())

    def test_git_comparison_errors_fail(self) -> None:
        for operation in ('rev-parse', 'merge-base', 'diff'):
            with self.subTest(operation=operation):
                result = self.execute(FAIL_GIT=operation)
                self.assertEqual(42, result.returncode)
                self.assertEqual({}, self.outputs())

    def test_aws_failures_are_not_treated_as_missing_images(self) -> None:
        for deployed, image_id in [(DEPLOYED, f'imageDigest={DEPLOYED}'), ('', f'imageTag={self.current}')]:
            with self.subTest(deployed=deployed):
                self.responses[image_id] = {'failure': 'An error occurred (AccessDeniedException)', 'status': 42}
                result = self.execute(IMAGE_UPDATE_DEPLOYED_DIGEST=deployed)
                self.assertEqual(42, result.returncode)
                self.assertEqual({}, self.outputs())

    def test_missing_deployed_image_fails(self) -> None:
        self.responses.clear()
        self.assertEqual(254, self.execute().returncode)
        self.assertEqual({}, self.outputs())

    def test_malformed_ecr_responses_fail(self) -> None:
        for response in ({'raw': 'not json'}, {}, {'imageDetails': []},
                         {'imageDetails': [{'imageDigest': 'invalid'}]},
                         {'imageDetails': [{'imageDigest': DEPLOYED, 'imageTags': [1]}]},
                         {'imageDetails': [{'imageDigest': CANDIDATE, 'imageTags': []}]}):
            with self.subTest(response=response):
                self.responses[f'imageDigest={DEPLOYED}'] = response
                self.assertNotEqual(0, self.execute().returncode)
                self.assertEqual({}, self.outputs())

    def test_exact_commit_lookup_validates_returned_tag(self) -> None:
        self.image(f'imageTag={self.current}', CANDIDATE, ['other'])
        self.assertNotEqual(0, self.execute(IMAGE_UPDATE_DEPLOYED_DIGEST='').returncode)
        self.assertEqual({}, self.outputs())

    def test_invalid_inputs_fail_without_aws_calls(self) -> None:
        for overrides in ({'IMAGE_UPDATE_REPOSITORY': '--help'}, {'IMAGE_UPDATE_AWS_REGION': ''},
                          {'IMAGE_UPDATE_COMMIT': 'main'}, {'IMAGE_UPDATE_DEPLOYED_DIGEST': 'sha256:bad'},
                          {'IMAGE_UPDATE_SOURCE_PATHS': ' \n '}):
            with self.subTest(overrides=overrides):
                self.assertNotEqual(0, self.execute(**overrides).returncode)
                self.assertEqual({}, self.outputs())
                self.assertFalse((self.root / 'calls').exists())

    def test_git_pathspecs_include_shared_inputs(self) -> None:
        self.current = self.commit('Directory.Build.props', 'shared build change')
        result = self.execute(IMAGE_UPDATE_SOURCE_PATHS='src/\n:(glob)Directory.Build.*')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'digest': '', 'build-required': 'true'}, self.outputs())


if __name__ == '__main__':
    unittest.main()
