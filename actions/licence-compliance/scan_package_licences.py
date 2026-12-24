import hashlib
import json
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import NotRequired, TypedDict, cast
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile


MAX_PACKAGE_TEXT_BYTES = 4 * 1024 * 1024


class Package(TypedDict):
    id: str
    purl: str
    declared_licenses_processed: NotRequired[dict[str, object]]
    binary_artifact: NotRequired[dict[str, dict[str, str]]]
    source_artifact: dict[str, object]
    vcs: dict[str, str]
    vcs_processed: dict[str, str]


class AnalysisResult(TypedDict):
    packages: list[Package]


class AnalyzerRun(TypedDict):
    result: AnalysisResult


class OrtResult(TypedDict):
    analyzer: AnalyzerRun
    scanner: NotRequired[dict[str, object]]


class ArchiveRequestHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"


def normalise_version(version: str) -> str:
    release, separator, prerelease = version.split("+", 1)[0].partition("-")
    numbers = release.split(".")
    if all(part.isdigit() for part in numbers):
        numbers = [part.lstrip("0") or "0" for part in numbers]
        numbers += ["0"] * (3 - len(numbers))
        if len(numbers) == 4 and numbers[-1] == "0":
            numbers.pop()
        release = ".".join(numbers)
    return (release + separator + prerelease).lower()


def read_packaged_licence(archive_path: Path, name: str, version: str) -> bytes | None:
    try:
        with ZipFile(archive_path) as archive:
            manifests = [
                entry for entry in archive.infolist()
                if "/" not in entry.filename and entry.filename.lower().endswith(".nuspec")
            ]
            if len(manifests) != 1 or manifests[0].file_size > MAX_PACKAGE_TEXT_BYTES:
                return None

            metadata = ET.fromstring(archive.read(manifests[0])).find("{*}metadata")
            if metadata is None:
                return None
            if metadata.findtext("{*}id", "").lower() != name:
                return None
            if normalise_version(metadata.findtext("{*}version", "")) != version:
                return None

            licence = metadata.find("{*}license")
            if licence is None or licence.get("type") != "file" or not licence.text:
                return None
            entry = archive.getinfo(licence.text.strip().replace("\\", "/"))
            if entry.is_dir() or entry.file_size > MAX_PACKAGE_TEXT_BYTES:
                return None
            return archive.read(entry)
    except (BadZipFile, ET.ParseError, KeyError, OSError):
        return None


def find_package_archive(
    cache: Path, name: str, version: str, expected_hash: dict[str, str],
) -> Path | None:
    archives = sorted(cache.glob(f"*/nupkg_{name}.{version}.dat"))
    if not archives:
        return None
    expected = expected_hash.get("value", "").lower()
    algorithm = expected_hash.get("algorithm", "").lower().replace("-", "")
    if expected and algorithm in {"sha1", "sha256", "sha512", "md5"}:
        for archive in archives:
            with archive.open("rb") as source:
                if hashlib.file_digest(source, algorithm).hexdigest() == expected:
                    return archive
        return None
    if len(archives) == 1:
        return archives[0]

    digests = set()
    for archive in archives:
        with archive.open("rb") as source:
            digests.add(hashlib.file_digest(source, "sha256").hexdigest())
    return archives[0] if len(digests) == 1 else None


def stage_licence_archives(
    packages: list[Package], cache: Path, archives: Path, port: int,
) -> list[Package]:
    candidates: list[Package] = []
    empty_vcs = {"type": "", "url": "", "revision": "", "path": ""}
    for package in packages:
        if package.get("declared_licenses_processed", {}).get("spdx_expression"):
            continue
        match = re.fullmatch(
            r"pkg:nuget/([a-z0-9_.-]+)@([a-z0-9.+-]+)", unquote(package.get("purl", "")).lower(),
        )
        if not match:
            continue
        name, version = match.groups()
        version = normalise_version(version)
        if name in {".", ".."} or version in {".", ".."}:
            continue
        archive_path = find_package_archive(
            cache, name, version, package.get("binary_artifact", {}).get("hash", {}),
        )
        if archive_path is None:
            continue
        licence = read_packaged_licence(archive_path, name, version)
        if licence is None:
            continue

        licence_archive = archives / f"{len(candidates)}.zip"
        with ZipFile(licence_archive, "w") as archive:
            archive.writestr("LICENSE", licence)

        candidates.append(package | {
            "source_artifact": {
                "url": f"http://127.0.0.1:{port}/{licence_archive.name}",
                "hash": {
                    "value": hashlib.sha256(licence_archive.read_bytes()).hexdigest(),
                    "algorithm": "SHA-256",
                },
            },
            "vcs": empty_vcs,
            "vcs_processed": empty_vcs,
        })
    return candidates


def register_gosim_licence(definition: Path, expected_hash: str, scratch: Path) -> dict[str, str]:
    with definition.open("rb") as source:
        content = source.read(MAX_PACKAGE_TEXT_BYTES + 1)
    if len(content) > MAX_PACKAGE_TEXT_BYTES or hashlib.sha256(content).hexdigest() != expected_hash:
        raise ValueError("GoSim ScanCode definition does not match the configured SHA-256.")

    licenses = scratch / "definitions" / "licenses"
    licenses.mkdir(parents=True)
    (licenses / definition.name).write_bytes(content)
    environment = os.environ | {"SCANCODE_LICENSE_INDEX_CACHE": str(scratch / "licence-index")}
    subprocess.run(
        ["scancode-reindex-licenses", "--additional-directory", str(licenses.parent)],
        check=True, env=environment,
    )
    return environment


def scan_licences(input_file: Path, results: Path, cache: Path, definition: Path) -> None:
    analysis = cast(OrtResult, json.loads(input_file.read_text()))
    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary)
        archives = scratch / "archives"
        archives.mkdir()
        handler = partial(ArchiveRequestHandler, directory=str(archives))
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            candidates = stage_licence_archives(
                analysis["analyzer"]["result"]["packages"], cache, archives, server.server_port,
            )
            if not candidates:
                print("No bundled NuGet licence files to scan.")
                return

            scan_input = scratch / "analyzer-result.json"
            scan_input.write_text(json.dumps(analysis | {
                "analyzer": analysis["analyzer"] | {
                    "result": analysis["analyzer"]["result"] | {"packages": candidates},
                },
            }))
            definition_hash = os.environ.get("ORT_GOSIM_LICENCE_DEFINITION_SHA256")
            scan_environment = (
                register_gosim_licence(definition, definition_hash, scratch) if definition_hash else None
            )

            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                subprocess.run([
                    "ort", "--warn", "scan", "-i", str(scan_input), "-o", str(scratch / "scan"),
                    "-f", "JSON", "--scanners", "ScanCode", "--package-types", "PACKAGE",
                ], check=True, env=scan_environment)
            finally:
                server.shutdown()
                thread.join()

        scanned = cast(OrtResult, json.loads((scratch / "scan" / "scan-result.json").read_text()))
        # Keep the dependency graph and real source provenance from the original analysis.
        analysis["scanner"] = scanned["scanner"]
        (results / "scan-result.json").write_text(json.dumps(analysis))


if __name__ == "__main__":
    scan_licences(
        Path("/analysis/analyzer-result.json"), Path("/results"), Path("/nuget-http-cache"),
        Path("/project/.ort/scancode-licences/licenses/gosim-proprietary.LICENSE"),
    )
