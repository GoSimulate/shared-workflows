# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Build and apply PostgreSQL RDS IAM migrations through a custom SSM tunnel."""

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path


class MigrationError(Exception):
    pass


def run(arguments: list[str], *, input_text: str | None = None, timeout: float | None = None) -> str:
    # Never echo command arguments or output: FluentMigrator can print credentials.
    with subprocess.Popen(
        arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(input_text, timeout=timeout)
        except BaseException as error:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            if isinstance(error, subprocess.TimeoutExpired):
                raise MigrationError(f"{Path(arguments[0]).name} timed out") from None
            raise
        if process.returncode:
            raise MigrationError(f"{Path(arguments[0]).name} failed with exit code {process.returncode}")
        return output.strip()


def inputs() -> dict[str, str]:
    values = {name: os.environ.get("MIGRATION_" + name.upper().replace("-", "_"), "") for name in (
        "project", "configuration", "processor", "aws-region", "allowed-account-ids",
        "migration-role-arn", "restore-role-arn", "relay-instance-id", "tunnel-document",
        "database-host", "database-port", "database-name", "database-user",
    )}
    for name, value in values.items():
        if not value or any(ord(character) < 32 for character in value):
            raise MigrationError(f"Invalid or missing {name}")
    patterns = {
        "aws-region": r"[a-z]{2}(?:-[a-z]+)+-\d+",
        "allowed-account-ids": r"\d{12}(?:\s*,\s*\d{12})*",
        "migration-role-arn": r"arn:aws(?:-us-gov|-cn)?:iam::\d{12}:role/[\w+=,.@/-]+",
        "restore-role-arn": r"arn:aws(?:-us-gov|-cn)?:iam::\d{12}:role/[\w+=,.@/-]+",
        "relay-instance-id": r"i-[a-f0-9]+",
        "tunnel-document": r"[\w.:-]+",
        "database-host": r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?",
        "database-port": r"\d+",
        "configuration": r"\w[\w.-]*",
    }
    for name, pattern in patterns.items():
        if not re.fullmatch(pattern, values[name]):
            raise MigrationError(f"Invalid {name}")
    if not 1 <= int(values["database-port"]) <= 65535:
        raise MigrationError("Invalid database-port")
    if values["processor"] != "PostgreSQL":
        raise MigrationError("Only the PostgreSQL processor is supported")
    for name in ("migration-role-arn", "restore-role-arn"):
        if values[name].split(":")[4] not in values["allowed-account-ids"].replace(" ", "").split(","):
            raise MigrationError(f"{name} is outside allowed-account-ids")
    return values


def project_path(value: str) -> Path:
    project = Path(value).resolve()
    if project.is_dir():
        projects = list(project.glob("*.csproj"))
        if len(projects) != 1:
            raise MigrationError("project directory must contain exactly one csproj")
        project = projects[0]
    if project.suffix != ".csproj" or not project.is_file():
        raise MigrationError("project must identify an existing csproj or its directory")
    return project


def prepare(values: dict[str, str]) -> None:
    project = project_path(values["project"])
    run(["dotnet", "tool", "restore"])
    run(["dotnet", "build", str(project), "--configuration", values["configuration"]])
    if shutil.which("session-manager-plugin") is None:
        with tempfile.TemporaryDirectory(prefix="fluent-plugin-") as directory:
            package = str(Path(directory) / "session-manager-plugin.deb")
            run(["curl", "--fail", "--silent", "--show-error", "--location",
                 "https://s3.amazonaws.com/session-manager-downloads/plugin/latest/ubuntu_64bit/session-manager-plugin.deb",
                 "--output", package])
            run(["sudo", "dpkg", "-i", package])


def quote_connection_value(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def mask(value: str) -> None:
    escaped = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::add-mask::{escaped}", flush=True)


def session_id(log: Path) -> str | None:
    match = re.search(r"SessionId:\s*([\w-]+)", log.read_text())
    return match[1] if match else None


def wait_for_tunnel(process: subprocess.Popen[bytes], log: Path, port: int, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise MigrationError("SSM tunnel exited before it became ready")
        if session_id(log):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return
            except OSError:
                pass
        time.sleep(0.1)
    raise MigrationError("SSM tunnel did not become ready within sixty seconds")


def migrate(values: dict[str, str]) -> None:
    project = project_path(values["project"])
    assembly = Path(run(["dotnet", "msbuild", str(project), "-nologo",
                         f"-property:Configuration={values['configuration']}", "-getProperty:TargetPath"]))
    if not assembly.is_absolute():
        assembly = project.parent / assembly
    if assembly.suffix != ".dll" or not assembly.is_file():
        raise MigrationError("MSBuild TargetPath does not identify an existing migration DLL")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    marker = "fluent-migrations-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="fluent-migrations-") as directory:
        work = Path(directory)
        ca = work / "rds-ca.pem"
        log = work / "tunnel.log"
        log.touch(mode=0o600)
        process = None
        hosts_added = False
        try:
            run(["curl", "--fail", "--silent", "--show-error", "--location",
                 "https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem", "--output", str(ca)])
            with log.open("wb") as output:
                process = subprocess.Popen([
                    "aws", "ssm", "start-session", "--target", values["relay-instance-id"],
                    "--document-name", values["tunnel-document"], "--parameters",
                    json.dumps({"localPortNumber": [str(port)]}),
                ], stdout=output, stderr=output, start_new_session=True)
            wait_for_tunnel(process, log, port)
            # Keep the real RDS hostname for VerifyFull and IAM token signing.
            hosts_added = True
            run(["sudo", "tee", "-a", "/etc/hosts"], input_text=f"127.0.0.1 {values['database-host']} # {marker}\n")
            token = run(["aws", "rds", "generate-db-auth-token", "--hostname", values["database-host"],
                         "--port", values["database-port"], "--username", values["database-user"]])
            if not token:
                raise MigrationError("RDS returned an empty authentication token")
            mask(token)
            connection = ";".join(f"{key}={quote_connection_value(value)}" for key, value in (
                ("Host", values["database-host"]), ("Port", str(port)),
                ("Database", values["database-name"]), ("Username", values["database-user"]),
                ("Password", token), ("SSL Mode", "VerifyFull"), ("Root Certificate", str(ca)), ("Timeout", "90"),
            ))
            mask(connection)
            os.environ["DOTNET_ROLL_FORWARD"] = "LatestMajor"
            run(["dotnet", "tool", "run", "dotnet-fm", "--", "migrate", "--processor", values["processor"],
                 "--assembly", str(assembly), "--connection", connection, "up"])
        finally:
            signal.alarm(0)
            # Finish cleanup even if a second cancellation signal arrives.
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            cleanup_failed = False
            if process is not None:
                session = session_id(log)
                if session:
                    try:
                        run(["aws", "ssm", "terminate-session", "--session-id", session], timeout=5)
                    except MigrationError:
                        cleanup_failed = True
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                finally:
                    # The AWS CLI may exit before its Session Manager child.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
            if hosts_added:
                try:
                    run(["sudo", "sed", "-i", f"/# {marker}$/d", "/etc/hosts"])
                except MigrationError:
                    cleanup_failed = True
            if cleanup_failed:
                raise MigrationError("Migration cleanup failed; inspect the SSM session and runner hosts file")


def interrupted(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def timed_out(signum: int, frame: object) -> None:
    raise MigrationError("Migration execution exceeded five minutes")


def main() -> int:
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        values = inputs()
        os.environ["AWS_REGION"] = values["aws-region"]
        os.environ["AWS_DEFAULT_REGION"] = values["aws-region"]
        if sys.argv[1:] == ["prepare"]:
            prepare(values)
        elif sys.argv[1:] == ["migrate"]:
            signal.signal(signal.SIGALRM, timed_out)
            signal.alarm(300)
            try:
                migrate(values)
            finally:
                signal.alarm(0)
        else:
            raise MigrationError("Expected prepare or migrate")
    except KeyboardInterrupt:
        print("Migration cancelled; cleanup attempted", file=sys.stderr)
        return 130
    except (MigrationError, OSError, ValueError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
