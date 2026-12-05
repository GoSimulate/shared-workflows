"""Record the composite credential boundary without obtaining AWS credentials."""
import json
import os
import sys
from pathlib import Path

values = {name: os.environ['FIXTURE_' + name.upper()] for name in (
    'role', 'region', 'accounts', 'duration', 'session', 'unset',
)}
with (Path(os.environ['TEST_ROOT']) / 'credentials').open('a') as output:
    output.write(json.dumps(values) + '\n')
if values['role'].endswith('/migrate') and os.environ.get('TEST_FAILURE') == 'assume':
    sys.exit(18)
