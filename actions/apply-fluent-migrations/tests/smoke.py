"""Prepare and inspect a hosted composite smoke with only credential actions replaced."""
import json
import os
import shutil
import sys
from pathlib import Path

ACTION = Path(__file__).resolve().parents[1]


def prepare() -> None:
    root = Path(os.environ['RUNNER_TEMP']) / 'migration-smoke'
    root.mkdir()
    (root / 'project').mkdir()
    (root / 'project/migration.csproj').touch()
    (root / 'migration output.dll').touch()
    binary = root / 'bin'
    binary.mkdir()
    for name in ('dotnet', 'aws', 'curl', 'sudo', 'session-manager-plugin'):
        path = binary / name
        path.write_text(f'#!{sys.executable}\n' + (ACTION / 'tests/tool_stub.py').read_text())
        path.chmod(0o755)
    destination = Path(os.environ['GITHUB_WORKSPACE']) / '.migration-smoke'
    destination.mkdir()
    action = (ACTION / 'action.yml').read_text()
    action = action.replace('aws-actions/configure-aws-credentials@v6.3.2',
                            './actions/apply-fluent-migrations/tests/credential-action')
    (destination / 'action.yml').write_text(action)
    shutil.copyfile(ACTION / 'migrate.py', destination / 'migrate.py')
    with Path(os.environ['GITHUB_ENV']).open('a') as environment:
        environment.write(f'TEST_ROOT={root}\nTMPDIR={root}\nSMOKE_PROJECT={root}/project\n')
    with Path(os.environ['GITHUB_PATH']).open('a') as paths:
        paths.write(str(binary) + '\n')


def verify() -> None:
    root = Path(os.environ['TEST_ROOT'])
    failure = os.environ.get('TEST_FAILURE', '')
    assert os.environ['SMOKE_OUTCOME'] == ('failure' if failure else 'success')
    assert json.loads(os.environ['SMOKE_OUTPUTS']) == {}
    credentials = [json.loads(line) for line in (root / 'credentials').read_text().splitlines()]
    expected_roles = [
        ('arn:aws:iam::123456789012:role/migrate', '1800'),
        ('arn:aws:iam::123456789012:role/deploy', '3600'),
    ]
    if failure == 'prepare':
        expected_roles = expected_roles[1:]
    assert [(value['role'], value['duration']) for value in credentials] == expected_roles
    assert all(value['region'] == 'eu-west-1' and value['accounts'] == '123456789012'
               and value['unset'] == 'true' for value in credentials)
    assert not (root / 'hosts').exists()
    assert not list(root.glob('fluent-migrations-*'))
    calls = [json.loads(line) for line in (root / 'calls').read_text().splitlines()]
    assert calls[:2] == [
        ['dotnet', 'tool', 'restore'],
        ['dotnet', 'build', str(root / 'project/migration.csproj'), '--configuration', 'Debug'],
    ]
    if failure not in ('assume', 'prepare'):
        assert ['aws', 'ssm', 'terminate-session', '--session-id', 'fixture-session'] in calls
        session = next(call for call in calls if call[:3] == ['aws', 'ssm', 'start-session'])
        assert session[session.index('--target') + 1] == 'i-123abc'
        assert session[session.index('--document-name') + 1] == 'database-tunnel'
    if failure not in ('tunnel', 'assume', 'prepare'):
        migrate = next(call for call in calls if call[:4] == ['dotnet', 'tool', 'run', 'dotnet-fm'])
        assert migrate[migrate.index('--assembly') + 1] == str(root / 'migration output.dll')
        connection = migrate[migrate.index('--connection') + 1]
        assert 'Host="database.example.rds.amazonaws.com"' in connection
        assert 'Database="smoke-jobs"' in connection
        assert 'Username="smoke-user"' in connection
        assert 'SSL Mode="VerifyFull"' in connection
        token = next(call for call in calls if call[:3] == ['aws', 'rds', 'generate-db-auth-token'])
        assert token[token.index('--port') + 1] == '6432'
    pid = root / 'tunnel-pid'
    if pid.exists():
        try:
            os.kill(int(pid.read_text()), 0)
        except ProcessLookupError:
            pass
        else:
            raise AssertionError('Tunnel process survived cleanup')


if __name__ == '__main__':
    if sys.argv[1:] == ['prepare']:
        prepare()
    elif sys.argv[1:] == ['verify']:
        verify()
    else:
        raise SystemExit('Expected prepare or verify')
