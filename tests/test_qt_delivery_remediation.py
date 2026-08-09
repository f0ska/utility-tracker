import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from qt_delivery import package_common
from qt_delivery.verify_windows_update_persistence import ZipLayoutError, extract_portable_zip


class WindowsPortableZipTests(unittest.TestCase):
    def _archive(self, root: Path, names: list[str]) -> Path:
        archive = root / "portable.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for name in names:
                bundle.writestr(name, "x")
        return archive

    def test_extract_requires_one_expected_executable_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = self._archive(root, ["UtilityTracker/UtilityTracker.exe", "../escape.exe"])
            with self.assertRaisesRegex(ZipLayoutError, "parent traversal"):
                extract_portable_zip(archive, root / "extract")

    def test_extract_rejects_missing_or_duplicate_expected_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for names in (["other.exe"], ["UtilityTracker/UtilityTracker.exe", "UtilityTracker/UtilityTracker.exe"]):
                with self.subTest(names=names):
                    with self.assertRaisesRegex(ZipLayoutError, "exactly one"):
                        extract_portable_zip(self._archive(root, names), root / "extract")


class PySideLicenseCopyTests(unittest.TestCase):
    def test_copies_metadata_declared_and_pep639_license_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dist = root / "sample-1.dist-info"
            licenses = dist / "licenses"
            licenses.mkdir(parents=True)
            (dist / "METADATA").write_text("Metadata-Version: 2.4\nLicense-File: COPYING\n")
            (licenses / "COPYING").write_text("notice")

            class Metadata:
                def get_all(self, name):
                    return ["COPYING"] if name == "License-File" else None

            class Distribution:
                files = (Path("sample-1.dist-info/METADATA"), Path("sample-1.dist-info/licenses/COPYING"))
                metadata = Metadata()

                def locate_file(self, item):
                    return root / item

            with patch.object(package_common, "distribution", return_value=Distribution()):
                package_common.copy_pyside_licenses(root / "out")
            self.assertTrue((root / "out/PySide6-Essentials/sample-1.dist-info/METADATA").is_file())
            self.assertTrue((root / "out/PySide6-Essentials/sample-1.dist-info/licenses/COPYING").is_file())

    def test_declared_missing_license_file_fails_closed(self):
        class Metadata:
            def get_all(self, name):
                return ["MISSING"] if name == "License-File" else None

        class Distribution:
            files = (Path("sample-1.dist-info/METADATA"),)
            metadata = Metadata()

            def locate_file(self, item):
                return Path(__file__)

        with tempfile.TemporaryDirectory() as directory, patch.object(
            package_common, "distribution", return_value=Distribution()
        ):
            with self.assertRaisesRegex(RuntimeError, "declared License-File"):
                package_common.copy_pyside_licenses(Path(directory) / "out")


if __name__ == "__main__":
    unittest.main()
