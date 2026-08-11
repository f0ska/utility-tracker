import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from qt_delivery import package_common
from qt_delivery.appimage_maps import CursorLibraryMapError, require_bundled_cursor_maps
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


ROOT = Path(__file__).resolve().parents[1]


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


class AppImageMapsTests(unittest.TestCase):
    def _maps(self, paths: list[str]) -> str:
        return "\n".join(f"7f00-7f01 r-xp 0 00:00 0 {path}" for path in paths)

    def test_cursor_maps_accept_only_bundled_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "squashfs-root"
            bundled = root / "usr/lib/libxcb-cursor.so.0"
            bundled.parent.mkdir(parents=True)
            bundled.touch()
            require_bundled_cursor_maps(self._maps([str(bundled)]), root)
            require_bundled_cursor_maps(self._maps([str(bundled), str(bundled)]), root)
            versioned = root / "usr/lib/libxcb-cursor.so.0.1.2"
            versioned.touch()
            require_bundled_cursor_maps(self._maps([str(versioned)]), root)
            unrelated = root / "usr/lib/libxcb-cursor.so.0not-a-version"
            unrelated.touch()
            require_bundled_cursor_maps(self._maps([str(bundled), str(unrelated)]), root)

    def test_cursor_maps_reject_none_host_and_deceptive_prefixes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "squashfs-root"
            bundled = root / "libxcb-cursor.so.0"
            bundled.parent.mkdir(parents=True)
            bundled.touch()
            host = base / "host/libxcb-cursor.so.0"
            host.parent.mkdir(parents=True)
            host.touch()
            deceptive = base / "squashfs-root-other/libxcb-cursor.so.0"
            deceptive.parent.mkdir(parents=True)
            deceptive.touch()
            escaped = root / "usr/lib/libxcb-cursor.so.0"
            escaped.parent.mkdir(parents=True)
            escaped.symlink_to(host)
            nonnumeric = root / "usr/lib/libxcb-cursor.so.0.debug"
            nonnumeric.touch()
            for maps in (
                "", self._maps([str(host)]), self._maps([str(bundled), str(host)]),
                self._maps([str(deceptive)]), self._maps([str(escaped)]), self._maps([str(nonnumeric)]),
                self._maps([str(bundled), str(nonnumeric)]),
            ):
                with self.subTest(maps=maps):
                    with self.assertRaises(CursorLibraryMapError):
                        require_bundled_cursor_maps(maps, root)


class AppImageVerifierDiagnosticsTests(unittest.TestCase):
    def _run_verifier(
        self, failure: str, ready: bool = True, require_extracted_appdir: bool = False,
        raw_output: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake = root / "fake-bin"
            fake.mkdir()
            artifact = root / "artifact"
            long_error_line = "GUI_STARTUP_ERROR line 1 " + ("x" * 214) + "€CAP_SENTINEL"
            artifact.write_text(
                "#!/bin/sh\n"
                "echo \"$TEST_UNSAFE\" >&2\n"
                + ("exit 7\n" if failure == "extract" else "")
                + ""
                "mkdir -p squashfs-root/usr/lib\n"
                "touch squashfs-root/usr/lib/libqxcb.so\n"
                "cat > squashfs-root/AppRun <<'EOF'\n#!/bin/sh\n"
                + ("[ \"$APPDIR\" = \"$PWD/squashfs-root\" ] || exit 3\n" if require_extracted_appdir else "")
                + (
                    f"printf '%s\\n' '{long_error_line}' >&2\ni=2\nwhile [ \"$i\" -le 25 ]; do printf 'GUI_STARTUP_ERROR line %s\\n' \"$i\" >&2; i=$((i + 1)); done\nexit 23\n" if failure == "wrapper-status" else
                    "echo \"$TEST_UNSAFE\" >&2\necho $$ > \"$TEST_PID_FILE\"\necho \"GUI_READY $$\"\nsleep 5\n" if ready else "sleep 5\n"
                )
                + "EOF\nchmod +x squashfs-root/AppRun\n"
            )
            artifact.chmod(0o755)
            (fake / "xvfb-run").write_text(
                "#!/bin/sh\n[ \"$1\" = -a ] && shift\n"
                "[ \"$1\" = -e ] && { error_file=$2; shift 2; }\n"
                "if [ \"$TEST_FAILURE\" = xvfb-startup ]; then printf '%s\\n' \"$TEST_UNSAFE\" > \"$error_file\"; exit 12; fi\n"
                "exec \"$@\"\n"
            )
            if failure == "exited":
                (fake / "xvfb-run").write_text("#!/bin/sh\nexit 0\n")
            (fake / "python3").write_text(
                "#!/bin/sh\ncase \"$1\" in *appimage_process.py) cat \"$TEST_PID_FILE\" ;; *appimage_maps.py) if [ \"$TEST_FAILURE\" = cursor ]; then echo \"$TEST_UNSAFE\" >&2; exit 1; fi; exit 0 ;; *) exec \"$REAL_PYTHON\" \"$@\" ;; esac\n"
            )
            (fake / "grep").write_text(
                "#!/bin/sh\ncase \"$*\" in *libqxcb*) if [ \"$TEST_FAILURE\" = qxcb ]; then exit 1; fi; exit 0 ;; *libxcb-image*) if [ \"$TEST_FAILURE\" = image ]; then exit 1; fi; exit 0 ;; esac\nexec /bin/grep \"$@\"\n"
            )
            (fake / "readelf").write_text("#!/bin/sh\n[ \"$TEST_FAILURE\" = needed ] && { echo no; exit 0; }; exec /usr/bin/readelf \"$@\"\n")
            for command in fake.iterdir():
                command.chmod(0o755)
            pid_file = root / "pid"
            environment = os.environ | {
                "PATH": f"{fake}:{os.environ['PATH']}", "REAL_PYTHON": sys.executable,
                "TEST_PID_FILE": str(pid_file), "TEST_FAILURE": failure,
                "TEST_UNSAFE": "/outside/path;$(not-a-command)\nsecond-line",
                "UTILITYTRACKER_SMOKE_READY_ATTEMPTS": "1",
            }
            if ready:
                # The fake AppRun writes its PID before the resolver is called.
                (fake / "xvfb-run").write_text(
                    "#!/bin/sh\n[ \"$1\" = -a ] && shift\n"
                    "[ \"$1\" = -e ] && shift 2\n"
                    "[ \"$QT_DEBUG_PLUGINS\" = 1 ] || exit 31\nexec \"$@\"\n"
                )
            return subprocess.run(
                [str(ROOT / "qt_delivery/verify_appimage_xcb.sh"), str(artifact)],
                text=not raw_output, capture_output=True, env=environment, timeout=10,
            )

    def test_named_readiness_and_map_needed_failures(self):
        cases = (("extract", False, "extraction"), ("timeout", False, "gui-ready-timeout"), ("exited", False, "gui-wrapper-exited-before-ready"), ("qxcb", True, "qxcb-map-missing"),
                 ("image", True, "xcb-image-map-missing"), ("needed", True, "qxcb-cursor-needed-missing"), ("cursor", True, "xcb-cursor-map-invalid"))
        for failure, ready, expected in cases:
            with self.subTest(expected=expected):
                result = self._run_verifier(failure, ready)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"VERIFY_FAIL:{expected}", result.stderr)
                self.assertNotIn("/outside/path", result.stderr)
                self.assertNotIn("not-a-command", result.stderr)
                self.assertNotIn("second-line", result.stderr)

    def test_clean_smoke_contract_has_no_host_cursor_library(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        smoke_section = workflow.split("Verify AppImage xcb plugin", 1)[1].split(
            "Upload tested Windows", 1
        )[0]
        self.assertIn("apt-get install -y --no-install-recommends xvfb xauth binutils", smoke_section)
        self.assertNotIn("libxcb-cursor0", smoke_section)

    def test_xvfb_startup_error_is_distinguished_and_sanitized(self):
        result = self._run_verifier("xvfb-startup", ready=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("VERIFY_FAIL:gui-wrapper-exited-before-ready", result.stderr)
        self.assertIn("VERIFY_DIAGNOSTIC:gui-launch-failure=xvfb-startup-error", result.stderr)
        self.assertIn("VERIFY_DIAGNOSTIC:xvfb-stderr-excerpt-begin", result.stderr)
        self.assertNotIn("/outside/path", result.stderr)
        self.assertNotIn("not-a-command", result.stderr)

    def test_child_qt_failure_is_distinguished_and_preflight_is_safe(self):
        result = self._run_verifier("wrapper-status", ready=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("VERIFY_DIAGNOSTIC:gui-launch-failure=child-or-qt-error", result.stderr)
        self.assertIn("VERIFY_DIAGNOSTIC:gui-preflight=apprun-executable,qxcb-present", result.stderr)

    def test_verifier_launches_apprun_with_extracted_appdir(self):
        result = self._run_verifier("appdir", require_extracted_appdir=True)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("VERIFY_FAIL:qxcb-cursor-needed-missing", result.stderr)
        self.assertNotIn("VERIFY_DIAGNOSTIC:gui-ready-marker=no", result.stderr)
        self.assertNotIn("VERIFY_FAIL:gui-wrapper-exited-before-ready", result.stderr)

    def test_early_wrapper_exit_reports_bounded_app_stderr_excerpt_and_failure(self):
        result = self._run_verifier("wrapper-status", ready=False, raw_output=True)
        self.assertNotEqual(0, result.returncode)
        stderr = result.stderr.decode("utf-8")
        self.assertIn("VERIFY_FAIL:gui-wrapper-exited-before-ready", stderr)
        self.assertIn("VERIFY_DIAGNOSTIC:gui-wrapper-exit-status=23", stderr)
        begin = "VERIFY_DIAGNOSTIC:app-stderr-excerpt-begin\n"
        end = "VERIFY_DIAGNOSTIC:app-stderr-excerpt-end\n"
        self.assertIn(begin, stderr)
        self.assertIn(end, stderr)
        excerpt = stderr.split(begin, 1)[1].split(end, 1)[0].splitlines()
        self.assertEqual(
            ["GUI_STARTUP_ERROR line 1 " + ("x" * 214) + "€"]
            + [f"GUI_STARTUP_ERROR line {line}" for line in range(2, 21)],
            excerpt,
        )
        self.assertNotIn("CAP_SENTINEL", stderr)
        self.assertNotIn("/outside/path", stderr)
        self.assertNotIn("not-a-command", stderr)
        self.assertNotIn("second-line", stderr)


if __name__ == "__main__":
    unittest.main()
