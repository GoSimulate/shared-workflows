import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scan_package_licences import Package, register_gosim_licence, stage_licence_archives


class PackagedLicenceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cache = self.root / "packages"
        self.archives = self.root / "archives"
        self.archives.mkdir()
        self.package: Package = {
            "id": "NuGet::Example:1.0.0",
            "purl": "pkg:nuget/Example@1.0.0",
            "source_artifact": {"url": ""},
            "vcs": {"url": "https://example.org"},
            "vcs_processed": {"url": "https://example.org"},
        }

    def write_package(
        self, manifest_id: str = "Example", declaration: str = "file", source: str = "feed",
        licence_text: str = "Declared licence text",
    ) -> Path:
        package = self.cache / source / "nupkg_example.1.0.0.dat"
        package.parent.mkdir(parents=True)
        with ZipFile(package, "w") as archive:
            archive.writestr("Example.nuspec", f"""
                <package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">
                  <metadata>
                    <id>{manifest_id}</id><version>1.0</version>
                    <license type="{declaration}">terms/licence.txt</license>
                  </metadata>
                </package>
            """)
            archive.writestr("terms/licence.txt", licence_text)
            archive.writestr("LICENSE", "Unrelated notice")
        return package

    def test_stages_only_the_declared_licence_for_the_analysed_package(self) -> None:
        self.write_package()

        (candidate,) = stage_licence_archives([self.package], self.cache, self.archives, 8000)
        self.assertEqual(self.package["id"], candidate["id"])
        self.assertEqual("http://127.0.0.1:8000/0.zip", candidate["source_artifact"]["url"])
        self.assertEqual("", candidate["vcs_processed"]["url"])
        with ZipFile(self.archives / "0.zip") as archive:
            self.assertEqual(["LICENSE"], archive.namelist())
            self.assertEqual(b"Declared licence text", archive.read("LICENSE"))

    def test_ignores_an_archive_for_a_different_package(self) -> None:
        self.write_package(manifest_id="Another.Package")

        self.assertEqual([], stage_licence_archives([self.package], self.cache, self.archives, 8000))

    def test_ignores_a_package_with_no_file_declaration(self) -> None:
        self.write_package(declaration="expression")

        self.assertEqual([], stage_licence_archives([self.package], self.cache, self.archives, 8000))

    def test_ignores_packages_with_recognised_declarations(self) -> None:
        self.write_package()
        self.package["declared_licenses_processed"] = {"spdx_expression": "MIT"}

        self.assertEqual([], stage_licence_archives([self.package], self.cache, self.archives, 8000))

    def test_selects_the_archive_matching_the_analyser_hash(self) -> None:
        self.write_package(source="earlier-feed", licence_text="Different feed text")
        correct = self.write_package()
        self.package["binary_artifact"] = {
            "hash": {"algorithm": "SHA-512", "value": hashlib.sha512(correct.read_bytes()).hexdigest()},
        }

        staged = stage_licence_archives([self.package], self.cache, self.archives, 8000)

        self.assertEqual([self.package["id"]], [package["id"] for package in staged])
        with ZipFile(self.archives / "0.zip") as archive:
            self.assertEqual(b"Declared licence text", archive.read("LICENSE"))

    def test_rejects_a_definition_that_differs_from_the_configured_hash(self) -> None:
        definition = self.root / "gosim-proprietary.LICENSE"
        definition.write_text("Substituted definition")

        with self.assertRaisesRegex(ValueError, "does not match"):
            register_gosim_licence(definition, "0" * 64, self.root)
