import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

from qt_delivery import bundle_linux_dependencies, package_common
from qt_delivery.appimage_maps import CursorLibraryMapError, require_bundled_cursor_maps
from qt_delivery.build_linux_layout import remove_optional_gtk3_platformtheme
from qt_delivery.verify_windows_update_persistence import (
    ReportedDatabasePathError,
    ZipLayoutError,
    _parse_lock_ready,
    _require_marker,
    _windows_suffix_matches,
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
            ("c:\\data\\external\\UTILITYTRACKER\\UTILITY_TRACKER.DB", (True, True)),
            ("C:/Data/External/utilitytracker-qt/utility_tracker.db", (True, False)),
            ("C:/Elsewhere/utilitytracker/utility_tracker.db", (False, False)),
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
    def test_copies_tzdata_metadata_and_declared_license_material(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            class Metadata:
                def get_all(self, name):
                    return ["LICENSE"] if name == "License-File" else None

            class Distribution:
                metadata = Metadata()

                def __init__(self, package):
                    self._package = package
                    dist = root / f"{package}-1.dist-info"
                    licenses = dist / "licenses"
                    licenses.mkdir(parents=True)
                    (dist / "METADATA").write_text("Metadata-Version: 2.4\nLicense-File: LICENSE\n")
                    (licenses / "LICENSE").write_text(f"{package} license")
                    self.files = (
                        Path(f"{package}-1.dist-info/METADATA"),
                        Path(f"{package}-1.dist-info/licenses/LICENSE"),
                    )

                def locate_file(self, item):
                    return root / item

            with patch.object(
                package_common, "distribution", side_effect=Distribution,
            ):
                package_common.copy_pyside_licenses(root / "out")
            self.assertTrue((root / "out/tzdata/tzdata-1.dist-info/METADATA").is_file())
            self.assertTrue((root / "out/tzdata/tzdata-1.dist-info/licenses/LICENSE").is_file())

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


class LinuxDependencyBundlingTests(unittest.TestCase):
    def _topology(self, root: Path) -> tuple[Path, Path, Path]:
        qt = root / "usr/bin/UtilityTracker/PySide6/Qt"
        plugin = qt / "plugins/platforms/libqxcb.so"
        gui = qt / "lib/libQt6Gui.so.6"
        for path in (plugin, gui):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        return plugin, gui, qt / "lib"

    def test_topology_requires_unique_matching_qxcb_and_qtgui(self):
        cases = ("missing-plugin", "duplicate-plugin", "missing-gui", "duplicate-gui", "mismatch")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "AppDir"
                plugin, gui, qt_lib = self._topology(root)
                if case == "missing-plugin":
                    plugin.unlink()
                elif case == "duplicate-plugin":
                    duplicate = root / "other/Qt/plugins/platforms/libqxcb.so"
                    duplicate.parent.mkdir(parents=True)
                    duplicate.touch()
                elif case == "missing-gui":
                    gui.unlink()
                elif case == "duplicate-gui":
                    (qt_lib / "libQt5Gui.so.5").touch()
                else:
                    plugin.unlink()
                    mismatch = root / "other/plugins/platforms/libqxcb.so"
                    mismatch_gui = root / "other/lib/libQt6Gui.so.6"
                    mismatch.parent.mkdir(parents=True)
                    mismatch.touch()
                    mismatch_gui.parent.mkdir(parents=True)
                    mismatch_gui.touch()
                with self.assertRaisesRegex(RuntimeError, "exactly one|Qt/plugins/platforms|Qt/lib|Qt directory"):
                    bundle_linux_dependencies.qt_topology(root)

    def test_topology_uses_only_internal_resolved_regular_qtgui(self):
        for case in ("internal-symlink", "external-symlink", "broken-symlink"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "AppDir"
                _, gui, qt_lib = self._topology(root)
                gui.unlink()
                link = qt_lib / gui.name
                if case == "internal-symlink":
                    target = qt_lib / "internal" / gui.name
                    target.parent.mkdir()
                    target.touch()
                    link.symlink_to(target.relative_to(qt_lib))
                    _, resolved_gui, resolved_lib = bundle_linux_dependencies.qt_topology(root)
                    self.assertEqual(target.resolve(), resolved_gui)
                    self.assertEqual(qt_lib.resolve(), resolved_lib)
                elif case == "external-symlink":
                    target = Path(directory) / "host" / gui.name
                    target.parent.mkdir()
                    target.touch()
                    link.symlink_to(target)
                    with self.assertRaisesRegex(RuntimeError, "regular file inside Qt/lib"):
                        bundle_linux_dependencies.qt_topology(root)
                else:
                    link.symlink_to("missing/libQt6Gui.so.6")
                    with self.assertRaisesRegex(RuntimeError, "cannot be resolved"):
                        bundle_linux_dependencies.qt_topology(root)

    def test_closure_members_are_patched_before_ldd_with_qtgui_first(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "AppDir"
            plugin, gui, destination = self._topology(root)
            bundled_a = destination / "libbundled-a.so"
            copied_b_source = Path(directory) / "host/libcopied-b.so.1.2"
            cursor_source = Path(directory) / "host/libxcb-cursor.so.0"
            egl_source = Path(directory) / "host/libEGL.so.1"
            for path in (bundled_a, copied_b_source, cursor_source, egl_source):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            copied_b = destination / "libcopied-b.so.1"
            original_runpaths = {
                plugin: "$ORIGIN/../../lib:$ORIGIN",
                gui: "$ORIGIN/../lib:$ORIGIN/../lib",
                bundled_a: "$ORIGIN/../lib:$ORIGIN/../lib:/host/qt",
                copied_b: "",
                destination / cursor_source.name: "",
                destination / egl_source.name: "",
            }
            runpaths = dict(original_runpaths)
            verified_runpaths: set[Path] = set()

            def check_output(command: list[str], *, text: bool, **kwargs: object) -> str:
                binary = Path(command[-1])
                if command[0] == "readelf":
                    return f" 0x000000000000001d (RUNPATH) Library runpath: [{runpaths[binary]}]\n"
                self.assertEqual("ldd", command[0])
                environment = cast(dict[str, str], kwargs["env"])
                self.assertEqual("C", environment["LC_ALL"])
                if binary != plugin:
                    self.assertIn(binary, verified_runpaths)
                return {
                    gui: f"libbundled-a.so => {bundled_a} (0x0)\n",
                    plugin: f"libcopied-b.so.1 => {copied_b_source} (0x0)\nlibxcb-cursor.so.0 => {cursor_source} (0x0)\n",
                    bundled_a: f"libEGL.so.1 => {egl_source} (0x0)\n",
                    copied_b: "statically linked\n",
                    destination / cursor_source.name: "statically linked\n",
                    destination / egl_source.name: "statically linked\n",
                }[binary]

            def set_rpath(command: list[str], *, check: bool) -> None:
                self.assertEqual("patchelf", command[0])
                binary = Path(command[-1])
                runpaths[binary] = command[-2]
                verified_runpaths.add(binary)

            with patch.object(bundle_linux_dependencies.subprocess, "check_output", side_effect=check_output), patch.object(
                bundle_linux_dependencies.subprocess, "run", side_effect=set_rpath
            ) as run:
                bundle_linux_dependencies.main(root)

            self.assertEqual(gui, Path(run.call_args_list[0].args[0][-1]))
            self.assertNotIn(plugin, [Path(call.args[0][-1]) for call in run.call_args_list])
            self.assertEqual(
                {gui, bundled_a, copied_b, destination / cursor_source.name, destination / egl_source.name},
                {Path(call.args[0][-1]) for call in run.call_args_list},
            )
            self.assertTrue(all(call.args[0][2] == "$ORIGIN" for call in run.call_args_list))
            self.assertTrue((destination / cursor_source.name).is_file())
            self.assertTrue((destination / egl_source.name).is_file())
            self.assertFalse((plugin.parent / cursor_source.name).exists())

    def test_qxcb_runpath_requires_safe_relative_qt_lib_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, _ = self._topology(Path(directory) / "AppDir")
            escape = plugin.parent.parent.parent / "lib/escape"
            outside = Path(directory) / "outside"
            outside.mkdir()
            escape.symlink_to(outside, target_is_directory=True)
            for runpath, error in (
                ("/host/qt", "unsafe DT_RUNPATH"),
                ("$ORIGIN/../lib", "lacks \\$ORIGIN/../../lib"),
                ("$ORIGIN/../../lib:$ORIGIN/../../../../host", "unsafe DT_RUNPATH"),
                ("$ORIGIN/../../lib:$ORIGIN/../../lib/escape", "unsafe DT_RUNPATH"),
            ):
                with self.subTest(runpath=runpath), patch.object(
                    bundle_linux_dependencies.subprocess,
                    "check_output",
                    return_value=f" 0x000000000000001d (RUNPATH) Library runpath: [{runpath}]\n",
                ):
                    with self.assertRaisesRegex(RuntimeError, error):
                        bundle_linux_dependencies.validate_qxcb_runpath(plugin)

    def test_unresolved_ldd_mapping_fails_closed(self):
        with patch.object(
            bundle_linux_dependencies.subprocess,
            "check_output",
            return_value="libmissing.so => not found\n",
        ):
            with self.assertRaisesRegex(RuntimeError, "unresolved ELF dependency"):
                bundle_linux_dependencies.dependencies(Path("libqxcb.so"))

    def test_ldd_parser_accepts_direct_absolute_paths_and_rejects_unknown_output(self):
        binary = Path("libqxcb.so")
        self.assertEqual(
            [bundle_linux_dependencies.LddDependency("libxcb-cursor.so.0", Path("/bundle/Qt/lib/libxcb-cursor.so.0"))],
            bundle_linux_dependencies.parse_ldd_output(
                "/bundle/Qt/lib/libxcb-cursor.so.0 (0x0)\nlinux-vdso.so.1 (0x0)\n", binary.name
            ),
        )
        with self.assertRaisesRegex(RuntimeError, "unparseable ELF dependency"):
            bundle_linux_dependencies.parse_ldd_output("unrecognised loader output\n", binary.name)

    def test_ldd_parser_rejects_requested_names_that_are_not_single_basenames(self):
        for requested in ("/tmp/libescape.so", "../libescape.so", "nested/libescape.so", ".", ".."):
            with self.subTest(requested=requested):
                with self.assertRaisesRegex(RuntimeError, "unparseable ELF dependency"):
                    bundle_linux_dependencies.parse_ldd_output(
                        f"{requested} => /bundle/Qt/lib/libescape.so (0x0)\n", "libqxcb.so"
                    )

    def test_ldd_parser_accepts_only_exact_trimmed_statically_linked_output(self):
        self.assertEqual([], bundle_linux_dependencies.parse_ldd_output("  statically linked\t\n", "libQt6Gui.so.6"))
        for output in ("\n", "not a dynamic executable\n", "statically  linked\n", "statically linked\nlinux-vdso.so.1 (0x0)\n", "statically linked\nstatically linked\n"):
            with self.subTest(output=output), self.assertRaisesRegex(RuntimeError, "unparseable ELF dependency"):
                bundle_linux_dependencies.parse_ldd_output(output, "libQt6Gui.so.6")

    def test_system_soname_policy_allows_only_documented_glibc_runtime_names(self):
        for name in (
            "libc.so.6", "libm.so.6", "libdl.so.2", "libpthread.so.0",
            "librt.so.1", "libresolv.so.2", "libutil.so.1", "ld-linux-x86-64.so.2",
        ):
            with self.subTest(name=name):
                self.assertTrue(bundle_linux_dependencies.is_system_library(name))
        for name in (
            "libc.so", "libc.so.999", "libpthread.so", "libpthread.so.31337",
            "libGL.so.1", "ld-linux-aarch64.so.1", "ld-linux-x86-64.so.3",
        ):
            with self.subTest(name=name):
                self.assertFalse(bundle_linux_dependencies.is_system_library(name))

    def test_ldd_parser_rejects_non_system_request_mapped_to_system_library(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            libc = root / "libc.so.6"
            libc.touch()
            deceptive = root / "libpretend.so.1"
            deceptive.symlink_to(libc)
            for resolved in (libc, deceptive):
                with self.subTest(resolved=resolved), patch.object(
                    bundle_linux_dependencies.subprocess,
                    "check_output",
                    return_value=f"libpretend.so.1 => {resolved} (0x0)\n",
                ), self.assertRaisesRegex(RuntimeError, "unparseable ELF dependency"):
                    bundle_linux_dependencies.dependencies(Path("libqxcb.so"))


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

    def test_egl_maps_require_exact_live_file_in_matching_qt_lib(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "squashfs-root"
            qt_lib = root / "usr/bin/UtilityTracker/PySide6/Qt/lib"
            egl = qt_lib / "libEGL.so.1"
            egl.parent.mkdir(parents=True)
            egl.touch()
            from qt_delivery.appimage_maps import require_qt_egl_maps

            require_qt_egl_maps(self._maps([str(egl)]), qt_lib)
            outside = Path(directory) / "host/libEGL.so.1"
            outside.parent.mkdir()
            outside.touch()
            debug = qt_lib / "libEGL.so.1.debug"
            debug.touch()
            deleted = f"{egl} (deleted)"
            for maps in (self._maps([str(debug)]), self._maps([deleted]), self._maps([str(outside)])):
                with self.subTest(maps=maps), self.assertRaises(CursorLibraryMapError):
                    require_qt_egl_maps(maps, qt_lib)


class AppImageVerifierDiagnosticsTests(unittest.TestCase):
    def _run_verifier(
        self, failure: str, ready: bool = True, require_extracted_appdir: bool = False,
        raw_output: bool = False,
    ) -> subprocess.CompletedProcess[Any]:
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
                "mkdir -p squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/plugins/platforms squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib\n"
                "touch squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/plugins/platforms/libqxcb.so squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Gui.so.6 squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libEGL.so.1 squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libxcb-cursor.so.0 squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6XcbQpa.so.6\n"
                "if [ \"$TEST_FAILURE\" = lexical-escape ] || [ \"$TEST_FAILURE\" = symlink-escape ]; then mkdir -p squashfs-root/usr/bin/outside; touch squashfs-root/usr/bin/outside/libxcb-cursor.so.0; fi\n"
                "if [ \"$TEST_FAILURE\" = cursor-ldd-host ]; then mkdir -p squashfs-root/host; touch squashfs-root/host/libxcb-cursor.so.0; fi\n"
                "if [ \"$TEST_FAILURE\" = system-loader ] || [ \"$TEST_FAILURE\" = deceptive-system ] || [ \"$TEST_FAILURE\" = deceptive-system-symlink ]; then mkdir -p squashfs-root/host; touch squashfs-root/host/ld-linux-x86-64.so.2; fi\n"
                "mkdir -p squashfs-root/host; touch squashfs-root/host/libc.so.6 squashfs-root/host/libm.so.6 squashfs-root/host/libdl.so.2 squashfs-root/host/libpthread.so.0 squashfs-root/host/librt.so.1 squashfs-root/host/libresolv.so.2 squashfs-root/host/libutil.so.1 squashfs-root/host/libc.so squashfs-root/host/libc.so.999 squashfs-root/host/libpthread.so squashfs-root/host/libpthread.so.31337\n"
                "[ \"$TEST_FAILURE\" != deceptive-system-symlink ] || ln -s ld-linux-x86-64.so.2 squashfs-root/host/libpretend.so.1\n"
                "if [ \"$TEST_FAILURE\" = wrong-qxcb-subtree ] || [ \"$TEST_FAILURE\" = wrong-qtgui-subtree ]; then mkdir -p squashfs-root/other/lib; touch squashfs-root/other/lib/libxcb-cursor.so.0 squashfs-root/other/lib/libQt6Core.so.6; fi\n"
                "[ \"$TEST_FAILURE\" != symlink-escape ] || ln -s ../../../../outside squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/escape\n"
                "if [ \"$TEST_FAILURE\" = qtgui-internal-symlink ]; then mkdir -p squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/internal; mv squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Gui.so.6 squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/internal/libQt6Gui.so.6; ln -s internal/libQt6Gui.so.6 squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Gui.so.6; fi\n"
                "if [ \"$TEST_FAILURE\" = qtgui-external-symlink ]; then mkdir -p squashfs-root/host; mv squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Gui.so.6 squashfs-root/host/libQt6Gui.so.6; ln -s ../../../../../../host/libQt6Gui.so.6 squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Gui.so.6; fi\n"
                "[ \"$TEST_FAILURE\" != qtgui-broken-symlink ] || { rm squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Gui.so.6; ln -s missing/libQt6Gui.so.6 squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Gui.so.6; }\n"
                + ("touch squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libQt6Optional.so.6\n" if failure == "optional-missing" else "")
                + (
                    "mkdir -p squashfs-root/other/lib\n"
                    "printf x > squashfs-root/other/lib/libEGL.so.1\n"
                    if failure == "egl-wrong-subtree" else ""
                )
                + "cat > squashfs-root/AppRun <<'EOF'\n#!/bin/sh\n"
                + ("[ \"$APPDIR\" = \"$PWD/squashfs-root\" ] || exit 3\n" if require_extracted_appdir else "")
                + (
                    f"printf '%s\\n' '{long_error_line}' >&2\ni=2\nwhile [ \"$i\" -le 25 ]; do printf 'GUI_STARTUP_ERROR line %s\\n' \"$i\" >&2; i=$((i + 1)); done\nexit 23\n" if failure == "wrapper-status" else
                    "echo 'GUI_READY 999999'\nsleep 5\n" if failure == "invalid-reported-pid" else
                    "echo \"$TEST_UNSAFE\" >&2\n"
                    + (
                        "exec \"$REAL_PYTHON\" - \"$APPDIR/other/lib/libEGL.so.1\" <<'PY'\n"
                        "import mmap, os, sys, time\n"
                        "with open(sys.argv[1], 'rb') as egl, mmap.mmap(egl.fileno(), 0, access=mmap.ACCESS_READ):\n"
                        "    with open(os.environ['TEST_PID_FILE'], 'w') as pid_file:\n"
                        "        pid_file.write(str(os.getpid()))\n"
                        "    print(f'GUI_READY {os.getpid()}', flush=True)\n"
                        "    time.sleep(5)\n"
                        "PY\n"
                        if failure == "egl-wrong-subtree" else
                        "echo $$ > \"$TEST_PID_FILE\"\necho \"GUI_READY $$\"\nsleep 5\n"
                    ) if ready else "sleep 5\n"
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
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  *appimage_process.py) case \"$TEST_FAILURE\" in resolver-unavailable) exit 127 ;; resolver-failed) echo \"$TEST_UNSAFE\" >&2; exit 2 ;; esac ;;\n"
                "  *appimage_maps.py)\n"
                "    case \"$2:$TEST_FAILURE\" in\n"
                "      cursor:cursor|egl:egl-missing) echo \"$TEST_UNSAFE\" >&2; exit 1 ;;\n"
                # Require a live mapping before letting the real Qt/lib check reject it.
                "      egl:egl-wrong-subtree)\n"
                "        /bin/grep -Fq \" $PWD/squashfs-root/other/lib/libEGL.so.1\" \"$4\" || exit 0\n"
                "        exec \"$REAL_PYTHON\" \"$@\" ;;\n"
                "    esac\n"
                "    exit 0 ;;\n"
                "esac\n"
                "exec \"$REAL_PYTHON\" \"$@\"\n"
            )
            (fake / "grep").write_text(
                "#!/bin/sh\ncase \"$*\" in *libqxcb*) if [ \"$TEST_FAILURE\" = qxcb ]; then exit 1; fi; exit 0 ;; *libxcb-image*) if [ \"$TEST_FAILURE\" = image ]; then exit 1; fi; exit 0 ;; *libEGL.so.1*) [ \"$TEST_FAILURE\" = egl-missing ] && exit 1; [ \"$TEST_FAILURE\" != egl-wrong-subtree ] && exit 0 ;; esac\nexec /bin/grep \"$@\"\n"
            )
            (fake / "ldd").write_text(
                "#!/bin/sh\n"
                "[ \"$LC_ALL\" = C ] || { echo 'locale was not normalized'; exit 0; }\n"
                "case \"$*\" in\n"
                "  *libQt6Optional.so.6*) echo 'liboptional-missing.so => not found' ;;\n"
                "  *libqxcb.so*)\n"
                "    [ \"$TEST_FAILURE\" = reachable-qxcb ] && echo 'libreachable-missing.so => not found'\n"
                "    [ \"$TEST_FAILURE\" = cursor-ldd-missing ] && echo 'libxcb-cursor.so.0 => not found'\n"
                "    [ \"$TEST_FAILURE\" = cursor-ldd-host ] && echo \"libxcb-cursor.so.0 => $PWD/squashfs-root/host/libxcb-cursor.so.0 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = wrong-qxcb-subtree ] && echo \"libxcb-cursor.so.0 => $PWD/squashfs-root/other/lib/libxcb-cursor.so.0 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = ldd-malformed ] && echo 'unexpected loader output'\n"
                "    [ \"$TEST_FAILURE\" = ldd-direct-absolute ] && echo \"$PWD/squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libxcb-cursor.so.0 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = relative-bundled ] && echo \"libQt6XcbQpa.so.6 => ./squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/plugins/platforms/../../lib/libQt6XcbQpa.so.6 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = lexical-escape ] && echo \"libxcb-cursor.so.0 => ./squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/../../../../outside/libxcb-cursor.so.0 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = symlink-escape ] && echo \"libxcb-cursor.so.0 => ./squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/escape/libxcb-cursor.so.0 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-loader ] && echo \"$PWD/squashfs-root/host/ld-linux-x86-64.so.2 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libc ] && echo \"$PWD/squashfs-root/host/libc.so.6 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libm ] && echo \"$PWD/squashfs-root/host/libm.so.6 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libdl ] && echo \"$PWD/squashfs-root/host/libdl.so.2 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libpthread ] && echo \"$PWD/squashfs-root/host/libpthread.so.0 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-librt ] && echo \"$PWD/squashfs-root/host/librt.so.1 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libresolv ] && echo \"$PWD/squashfs-root/host/libresolv.so.2 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libutil ] && echo \"$PWD/squashfs-root/host/libutil.so.1 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libc-unversioned ] && echo \"$PWD/squashfs-root/host/libc.so (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libc-unexpected-version ] && echo \"$PWD/squashfs-root/host/libc.so.999 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libpthread-unversioned ] && echo \"$PWD/squashfs-root/host/libpthread.so (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = system-libpthread-unexpected-version ] && echo \"$PWD/squashfs-root/host/libpthread.so.31337 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = deceptive-system ] && echo \"libpretend.so.1 => $PWD/squashfs-root/host/ld-linux-x86-64.so.2 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" = deceptive-system-symlink ] && echo \"libpretend.so.1 => $PWD/squashfs-root/host/libpretend.so.1 (0x0)\"\n"
                "    [ \"$TEST_FAILURE\" != reachable-qxcb ] && [ \"$TEST_FAILURE\" != cursor-ldd-missing ] && [ \"$TEST_FAILURE\" != cursor-ldd-host ] && [ \"$TEST_FAILURE\" != wrong-qxcb-subtree ] && [ \"$TEST_FAILURE\" != ldd-malformed ] && [ \"$TEST_FAILURE\" != ldd-direct-absolute ] && [ \"$TEST_FAILURE\" != lexical-escape ] && [ \"$TEST_FAILURE\" != symlink-escape ] && [ \"$TEST_FAILURE\" != deceptive-system ] && [ \"$TEST_FAILURE\" != deceptive-system-symlink ] && echo \"libxcb-cursor.so.0 => $PWD/squashfs-root/usr/bin/UtilityTracker/PySide6/Qt/lib/libxcb-cursor.so.0 (0x0)\"\n"
                "    ;;\n"
                "  *libQt6Gui.so.6*) [ \"$TEST_FAILURE\" = reachable-qtgui ] && echo 'libreachable-missing.so => not found'; [ \"$TEST_FAILURE\" = wrong-qtgui-subtree ] && echo \"libQt6Core.so.6 => $PWD/squashfs-root/other/lib/libQt6Core.so.6 (0x0)\"; [ \"$TEST_FAILURE\" = ldd-static-mixed ] && { echo 'statically linked'; echo 'linux-vdso.so.1 (0x0)'; }; [ \"$TEST_FAILURE\" = ldd-static-duplicate ] && { echo 'statically linked'; echo 'statically linked'; }; [ \"$TEST_FAILURE\" != reachable-qtgui ] && [ \"$TEST_FAILURE\" != wrong-qtgui-subtree ] && [ \"$TEST_FAILURE\" != ldd-static-mixed ] && [ \"$TEST_FAILURE\" != ldd-static-duplicate ] && echo '  statically linked  ' ;;\n"
                "esac\n"
                "exit 0\n"
            )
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
                 ("image", True, "xcb-image-map-missing"), ("cursor", True, "xcb-cursor-map-invalid"),
                 ("egl-missing", True, "egl-map-missing-or-invalid"), ("egl-wrong-subtree", True, "egl-map-missing-or-invalid"))
        for failure, ready, expected in cases:
            with self.subTest(expected=expected):
                result = self._run_verifier(failure, ready)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"VERIFY_FAIL:{expected}", result.stderr)
                self.assertNotIn("/outside/path", result.stderr)
                self.assertNotIn("not-a-command", result.stderr)
                self.assertNotIn("second-line", result.stderr)

    def test_verifier_uses_reported_wrapper_pid_without_appimage_executable_discovery(self):
        result = self._run_verifier("none")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_qtgui_topology_accepts_internal_symlink_and_rejects_external_or_broken_links(self):
        accepted = self._run_verifier("qtgui-internal-symlink")
        self.assertEqual(0, accepted.returncode, accepted.stderr)
        for failure in ("qtgui-external-symlink", "qtgui-broken-symlink"):
            with self.subTest(failure=failure):
                result = self._run_verifier(failure)
                self.assertIn("VERIFY_FAIL:qtgui-topology-invalid", result.stderr)

    def test_clean_smoke_contract_has_no_host_cursor_library(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        smoke_section = workflow.split("Verify AppImage xcb plugin", 1)[1].split(
            "Upload tested Windows", 1
        )[0]
        self.assertIn("docker run --rm --volume \"$PWD:/work:ro\"", smoke_section)
        self.assertIn('"$UBUNTU_2204_IMAGE" bash -lc', smoke_section)
        self.assertIn("apt-get install -y --no-install-recommends xvfb xauth binutils python3", smoke_section)
        self.assertIn("! dpkg-query -W libxcb-cursor0", smoke_section)
        self.assertNotIn("docker build", smoke_section)
        self.assertNotIn("--target", smoke_section)
        self.assertNotIn("utilitytracker-qt-", smoke_section)

    def test_pid_resolution_distinguishes_unavailable_resolver_invalid_pid_and_failure(self):
        cases = (
            ("resolver-unavailable", "gui-pid-resolver-unavailable"),
            ("invalid-reported-pid", "gui-reported-pid-invalid"),
            ("resolver-failed", "gui-pid-resolver-failed"),
        )
        for failure, expected in cases:
            with self.subTest(expected=expected):
                result = self._run_verifier(failure)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"VERIFY_FAIL:{expected}", result.stderr)
                self.assertNotIn("/outside/path", result.stderr)
                self.assertNotIn("not-a-command", result.stderr)

    def test_loader_gate_uses_only_runtime_roots_and_rejects_reachable_missing_dependencies(self):
        optional = self._run_verifier("optional-missing")
        self.assertEqual(0, optional.returncode, optional.stderr)
        self.assertNotIn("VERIFY_FAIL:closure-ldd-unresolved", optional.stderr)
        for failure in ("reachable-qxcb", "reachable-qtgui"):
            with self.subTest(failure=failure):
                result = self._run_verifier(failure)
                self.assertIn("VERIFY_FAIL:closure-ldd-unresolved", result.stderr)

    def test_loader_gate_requires_matching_qt_lib_and_parseable_ldd(self):
        direct = self._run_verifier("ldd-direct-absolute")
        self.assertEqual(0, direct.returncode, direct.stderr)
        relative_bundled = self._run_verifier("relative-bundled")
        self.assertEqual(0, relative_bundled.returncode, relative_bundled.stderr)
        statically_linked = self._run_verifier("ldd-static-qtgui")
        self.assertEqual(0, statically_linked.returncode, statically_linked.stderr)
        for system_library in (
            "system-loader", "system-libc", "system-libm", "system-libdl", "system-libpthread",
            "system-librt", "system-libresolv", "system-libutil",
        ):
            with self.subTest(system_library=system_library):
                result = self._run_verifier(system_library)
                self.assertEqual(0, result.returncode, result.stderr)
        for failure, expected in (
            ("wrong-qxcb-subtree", "closure-ldd-host-resolution"),
            ("wrong-qtgui-subtree", "closure-ldd-host-resolution"),
            ("lexical-escape", "closure-ldd-host-resolution"),
            ("symlink-escape", "closure-ldd-host-resolution"),
            ("ldd-malformed", "closure-ldd-unparseable"),
            ("deceptive-system", "closure-ldd-unparseable"),
            ("deceptive-system-symlink", "closure-ldd-unparseable"),
            ("system-libc-unversioned", "closure-ldd-host-resolution"),
            ("system-libc-unexpected-version", "closure-ldd-host-resolution"),
            ("system-libpthread-unversioned", "closure-ldd-host-resolution"),
            ("system-libpthread-unexpected-version", "closure-ldd-host-resolution"),
            ("ldd-static-mixed", "closure-ldd-unparseable"),
            ("ldd-static-duplicate", "closure-ldd-unparseable"),
            ("cursor-ldd-host", "closure-ldd-host-resolution"),
        ):
            with self.subTest(failure=failure):
                result = self._run_verifier(failure)
                self.assertIn(f"VERIFY_FAIL:{expected}", result.stderr)
                if failure == "cursor-ldd-host":
                    self.assertIn("VERIFY_DIAGNOSTIC:closure-ldd-dependency=libxcb-cursor.so.0,expected=matching-qt-lib", result.stderr)
                    self.assertNotIn("squashfs-root/host/libxcb-cursor.so.0", result.stderr)
                if failure.startswith("wrong-") or failure.endswith("escape"):
                    self.assertIn("VERIFY_DIAGNOSTIC:closure-ldd-dependency=lib", result.stderr)
                    self.assertIn("expected=matching-qt-lib", result.stderr)
                    self.assertNotIn("squashfs-root/other", result.stderr)
                    self.assertNotIn("../../", result.stderr)
                    self.assertNotIn("/escape/", result.stderr)

    def test_transitive_cursor_ldd_and_maps_are_required_without_direct_needed_entry(self):
        accepted = self._run_verifier("appdir", require_extracted_appdir=True)
        self.assertEqual(0, accepted.returncode, accepted.stderr)
        for failure, expected in (
            ("cursor-ldd-missing", "closure-ldd-unresolved"),
            ("cursor-ldd-host", "closure-ldd-host-resolution"),
        ):
            with self.subTest(failure=failure):
                result = self._run_verifier(failure)
                self.assertIn(f"VERIFY_FAIL:{expected}", result.stderr)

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
        self.assertEqual(0, result.returncode, result.stderr)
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
