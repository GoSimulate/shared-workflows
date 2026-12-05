"""External tool fixture; never contacts AWS or changes the runner hosts file."""
import json
import os
import socket
import sys
import time
from pathlib import Path

name = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ['TEST_ROOT'])
with (root / 'calls').open('a') as output:
    output.write(json.dumps([name, *args]) + '\n')
if name == 'dotnet':
    if args[0] == 'build' and os.environ.get('TEST_FAILURE') == 'prepare':
        sys.exit(20)
    if args[0] == 'msbuild':
        print(os.environ.get('TEST_ASSEMBLY', str(root / 'migration output.dll')))
    elif args[:4] == ['tool', 'run', 'dotnet-fm', '--']:
        (root / 'migration-started').touch()
        if os.environ.get('TEST_CANCEL'):
            time.sleep(60)
        if os.environ.get('TEST_FAILURE') == 'migration':
            print(args, file=sys.stderr)
            sys.exit(19)
elif name == 'curl':
    Path(args[args.index('--output') + 1]).write_text('fixture CA')
elif name == 'aws':
    if args[:2] == ['rds', 'generate-db-auth-token']:
        print('secret-token;with"quotes')
    elif args[:2] == ['ssm', 'start-session']:
        print('Starting session with SessionId: fixture-session', flush=True)
        if os.environ.get('TEST_FAILURE') == 'tunnel':
            sys.exit(12)
        port = int(json.loads(args[-1])['localPortNumber'][0])
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', port))
            listener.listen()
            (root / 'tunnel-pid').write_text(str(os.getpid()))
            while True:
                connection, _ = listener.accept()
                connection.close()
elif name == 'sudo':
    if args[0] == 'tee':
        (root / 'hosts').write_text(sys.stdin.read())
    elif args[0] == 'sed':
        (root / 'hosts').unlink(missing_ok=True)
