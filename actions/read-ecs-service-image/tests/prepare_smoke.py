import json
import os
from pathlib import Path

from test_read_service_image import DEFINITION, SERVICE

root = Path(os.environ["RUNNER_TEMP"]) / "ecs-image-smoke"
root.mkdir(exist_ok=True)
stub = root / "aws"
stub.write_bytes(Path(__file__).with_name("aws_fixture.py").read_bytes())
stub.chmod(0o755)
(root / "describe-services.json").write_text(json.dumps({"services": [SERVICE], "failures": []}))
(root / "describe-task-definition.json").write_text(json.dumps({"taskDefinition": DEFINITION}))
with Path(os.environ["GITHUB_PATH"]).open("a") as output:
    output.write(str(root) + "\n")
with Path(os.environ["GITHUB_ENV"]).open("a") as output:
    output.write(f"ECS_IMAGE_FIXTURES={root}\n")
