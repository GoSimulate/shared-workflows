#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys


arguments = sys.argv[1:]
state = Path(os.environ['AWS_STUB_STATE'])
fixture = json.loads(state.read_text())
expected = fixture.pop(0)
state.write_text(json.dumps(fixture))
with Path(os.environ['AWS_STUB_LOG']).open('a') as log:
    log.write(json.dumps(arguments) + '\n')
assert arguments == expected['arguments'], (arguments, expected['arguments'])
print(expected.get('raw', json.dumps(expected.get('response', {}))))
sys.exit(expected.get('exit', 0))
