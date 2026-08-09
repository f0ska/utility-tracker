import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from qt_delivery import package_common
from qt_delivery.build_linux_layout import remove_optional_gtk3_platformtheme
from qt_delivery.verify_windows_update_persistence import (
    ReportedDatabasePathError,
    ZipLayoutError,
    _parse_lock_ready,
    _windows_suffix_matches,
    _require_marker,
    _write_marker,
    extract_portable_zip,
)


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

    def test_lock_ready_parser_rejects_zero_duplicate_and_empty_reports(self):
        for output, expected in (("", "did not report"), ("LOCK_READY a\nLOCK_READY b\n", "multiple"), ("LOCK_READY \n", "empty")):
            with self.subTest(output=output):
                with self.assertRaisesRegex(ReportedDatabasePathError, expected):
                    _parse_lock_ready(output)

    def test_windows_suffix_model_is_case_and_separator_insensitive_but_not_outside(self):
        root = Path("C:/Data/External")
        cases = (
            ("c:\\data\\external\\UTILITYTRACKER-QT\\UTILITY_TRACKER.DB", (True, True)),
            ("C:/Data/External/wrong/utility_tracker.db", (True, False)),
            ("C:/Elsewhere/utilitytracker-qt/utility_tracker.db", (False, False)),
        )
        from pathlib import PureWindowsPath
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(expected, _windows_suffix_matches(PureWindowsPath(path), PureWindowsPath(root)))

    def test_marker_connections_close_once_on_success_and_failure(self):
        database = Path("marker.sqlite3")
        for helper, result in ((_write_marker, None), (_require_marker, (1,))):
            with self.subTest(helper=helper.__name__):
                connection = MagicMock()
                connection.execute.return_value.fetchone.return_value = result
                with patch("qt_delivery.verify_windows_update_persistence.sqlite3.connect", return_value=connection):
                    helper(database, "marker")
                connection.close.assert_called_once_with()
        for helper in (_write_marker, _require_marker):
            with self.subTest(failure=helper.__name__):
                connection = MagicMock()
                connection.execute.side_effect = RuntimeError("probe failure")
                with patch("qt_delivery.verify_windows_update_persistence.sqlite3.connect", return_value=connection):
                    with self.assertRaisesRegex(RuntimeError, "probe failure"):
                        helper(database, "marker")
                connection.close.assert_called_once_with()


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

    def test_metadata_only_distribution_and_unrelated_scripts_entry_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dist = root / "sample-1.dist-info"
            dist.mkdir()
            (dist / "METADATA").write_text("Metadata-Version: 2.4\n")

            class Metadata:
                def get_all(self, name):
                    return None

            class Distribution:
                files = (Path("sample-1.dist-info/METADATA"), Path("../../Scripts/tool"))
                metadata = Metadata()

                def locate_file(self, item):
                    return root / item

            with patch.object(package_common, "distribution", return_value=Distribution()):
                package_common.copy_pyside_licenses(root / "out")
            self.assertTrue((root / "out/PySide6-Essentials/sample-1.dist-info/METADATA").is_file())


class LinuxLayoutTests(unittest.TestCase):
    def test_removes_only_gtk3_platformtheme_and_preserves_xcb_xdg(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            theme = root / "plugins/platformthemes"
            theme.mkdir(parents=True)
            for path in (theme / "libqgtk3.so", theme / "libqxdgdesktopportal.so", root / "plugins/platforms/libqxcb.so"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            remove_optional_gtk3_platformtheme(root)
            self.assertFalse((theme / "libqgtk3.so").exists())
            self.assertTrue((theme / "libqxdgdesktopportal.so").exists())


if __name__ == "__main__":
    unittest.main()
