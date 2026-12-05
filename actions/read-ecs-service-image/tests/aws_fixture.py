#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
root = Path(os.environ["ECS_IMAGE_FIXTURES"])
operation = args[1]
if operation not in ("describe-services", "describe-task-definition"):
    raise SystemExit(99)
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\n")
if os.environ.get("ECS_IMAGE_FAIL") == operation:
    raise SystemExit(1)
print((root / (operation + ".json")).read_text())
