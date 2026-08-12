import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qt_delivery.appimage_process import find_application_child, resolve_reported_gui_pid
from qt_packaging import distribution_files, resource_path


ROOT = Path(__file__).resolve().parents[1]


class QtPackagingInventoryTests(unittest.TestCase):
    def test_source_inventory_names_only_tracked_delivery_material(self):
        inventory = distribution_files(ROOT)
        self.assertEqual(ROOT / "icon.svg", inventory.icon)
        self.assertEqual(ROOT / "LICENSE", inventory.license)
        self.assertTrue(inventory.license.is_file())
        self.assertEqual(ROOT / "THIRD_PARTY_NOTICES.md", inventory.third_party_notices)
        self.assertIn(ROOT / "qt_app.py", inventory.runtime_sources)
        self.assertIn(ROOT / "db_migrations.py", inventory.runtime_sources)

    def test_frozen_resource_path_uses_pyinstaller_bundle_root(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(
            sys, "_MEIPASS", "/bundle", create=True
        ):
            self.assertEqual(Path("/bundle/icon.svg"), resource_path("icon.svg"))

    def test_resource_path_rejects_parent_escape(self):
        with self.assertRaises(ValueError):
            resource_path("../utility_tracker.db")


class QtPackagingWorkflowTests(unittest.TestCase):
    def test_workflow_uses_native_matrix_and_exact_release_gate(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        pins = (ROOT / "qt_delivery/tool-pins.env").read_text(encoding="utf-8")
        self.assertIn("ubuntu-22.04", workflow)
        self.assertIn("windows-2022", workflow)
        self.assertIn("^v[0-9]+\\.[0-9]+\\.[0-9]+$", workflow)
        self.assertIn("retention-days: 14", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("contents: write", workflow)
        self.assertIn("gh release upload", workflow)
        self.assertNotIn("gh release create", workflow.split("release:", 1)[0])
        self.assertIn("source qt_delivery/tool-pins.env", workflow)
        self.assertIn("sha256sum -c", workflow)
        self.assertIn("ubuntu@sha256:0d779ea97881505f5ef0039336ee85edba27519bdba968c284c86ee066a973c8", pins)
        self.assertIn("appimagetool/releases/download/1.9.1/", pins)
        self.assertIn("ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0", pins)
        self.assertIn("8c8c91f762b412a19f4e8d2c4b35afb98f2d7c81", pins)
        build_section = workflow.split("Build AppImage on Ubuntu 22.04 glibc baseline", 1)[1].split(
            "Verify AppImage xcb plugin", 1
        )[0]
        smoke_section = workflow.split("Verify AppImage xcb plugin", 1)[1].split(
            "Upload tested Windows", 1
        )[0]
        self.assertIn("test ! -e dist/UtilityTracker-x86_64.AppImage", build_section)
        self.assertIn('"$UBUNTU_2204_IMAGE" bash -lc', build_section)
        self.assertIn("-e APPIMAGETOOL_URL -e APPIMAGETOOL_SHA256", build_section)
        self.assertIn('"$PWD:/work:rw"', build_section)
        self.assertIn("apt-get update", build_section)
        self.assertIn("python3-dev", build_section)
        self.assertIn("libxcb-cursor0", build_section)
        self.assertIn("curl --fail --location --silent --show-error", build_section)
        self.assertIn("sha256sum -c -", build_section)
        self.assertIn("set -euo pipefail", smoke_section)
        self.assertIn('"$UBUNTU_2204_IMAGE" bash -lc', smoke_section)
        self.assertIn('"$PWD:/work:ro"', smoke_section)
        self.assertIn("apt-get update", smoke_section)
        self.assertIn("xvfb xauth binutils python3", smoke_section)
        self.assertIn("dpkg-query -W libxcb-cursor0", smoke_section)
        self.assertIn("/work/dist/UtilityTracker-x86_64.AppImage", smoke_section)
        self.assertNotIn("docker build", build_section + smoke_section)
        self.assertNotIn("--target", build_section + smoke_section)
        self.assertNotIn("utilitytracker-qt-", build_section + smoke_section)
        expected_action_pins = {
            "actions/checkout": ("v5.0.0", "08c6903cd8c0fde910a37f88322edcfb5dd907a8"),
            "actions/setup-python": ("v6.2.0", "a309ff8b426b58ec0e2a45f0f869d46889d02405"),
            "actions/upload-artifact": ("v6.0.0", "b7c566a772e6b6bfb58ed0dc250532a479d7789f"),
            "actions/download-artifact": ("v7.0.0", "37930b1c2abaa49bbe596cd826c3c89aef350131"),
        }
        for action, (version, pin) in expected_action_pins.items():
            with self.subTest(action=action):
                self.assertRegex(
                    workflow,
                    rf"# {re.escape(action)} {re.escape(version)}\n\s*(?:- )?uses: {re.escape(action)}@{pin}(?:\n|$)",
                )
        action_refs = re.findall(r"^\s*- uses: [^@\s]+@([^\s]+)$", workflow, re.MULTILINE)
        self.assertTrue(action_refs)
        for reference in action_refs:
            self.assertRegex(reference, r"^[0-9a-f]{40}$")

    def test_delivery_scripts_do_not_import_the_gtk_entrypoint(self):
        delivery = ROOT / "qt_delivery"
        text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in delivery.rglob("*")
            if path.suffix in {".py", ".sh"}
        )
        self.assertNotIn("from app import", text)
        self.assertNotIn("import app", text)

    def test_gui_probe_uses_qapplication_and_timer_readiness_not_lock_probe(self):
        source = (ROOT / "qt_app.py").read_text(encoding="utf-8")
        self.assertIn('"--gui-probe"', source)
        self.assertIn("create_qt_application", source)
        self.assertIn("QTimer.singleShot(0, ready)", source)
        probe_section = source.split('if parsed.gui_probe is not None:', 1)[1].split(
            'if parsed.lock_probe is not None:', 1
        )[0]
        self.assertNotIn("lock-probe", probe_section)
        verifier = (ROOT / "qt_delivery/verify_appimage_xcb.sh").read_text(encoding="utf-8")
        self.assertIn("--gui-probe 15", verifier)
        self.assertIn("GUI_READY", verifier)
        self.assertIn("libxcb-image\\.so\\.0", verifier)
        self.assertIn("appimage_maps.py", verifier)
        self.assertIn("unset QT_QPA_PLATFORMTHEME", verifier)
        self.assertIn("libqgtk3", verifier)
        layout = (ROOT / "qt_delivery/build_linux_layout.py").read_text(encoding="utf-8")
        self.assertIn("remove_optional_gtk3_platformtheme", layout)
        self.assertIn("libqxdgdesktopportal.so", layout)

    def test_fresh_root_process_uses_external_packaging_and_repo_qt_delivery(self):
        script = """
import pathlib
import packaging
import packaging.requirements
import qt_delivery

root = pathlib.Path.cwd().resolve()
external = pathlib.Path(packaging.__file__).resolve()
delivery = pathlib.Path(qt_delivery.__file__).resolve()
assert root not in external.parents
assert root in delivery.parents
"""
        completed = subprocess.run(
            [sys.executable, "-c", script], cwd=ROOT, text=True, capture_output=True,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertFalse((ROOT / "packaging").exists())
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        self.assertIn("python -m qt_delivery.build_windows", workflow)
        self.assertIn("python -m qt_delivery.verify_windows_lock", workflow)
        self.assertIn("qt_delivery/build_linux_appimage.sh", workflow)
        self.assertIn("qt_delivery/verify_appimage_xcb.sh", workflow)
        owned_sources = [
            workflow,
            *(path.read_text(encoding="utf-8") for path in (ROOT / "qt_delivery").glob("*.py")),
            *(path.read_text(encoding="utf-8") for path in (ROOT / "qt_delivery").glob("*.sh")),
        ]
        self.assertFalse(any(re.search(r"(?:^|[\s'\"/])packaging(?:[/.])", source) for source in owned_sources))


class AppImageProcessTests(unittest.TestCase):
    def _process(self, proc: Path, pid: int, parent: int, executable: str) -> None:
        process = proc / str(pid)
        process.mkdir()
        (process / "status").write_text(f"Name:\ttest\nPPid:\t{parent}\n")
        (process / "exe").symlink_to(executable)

    def test_selects_real_application_child_not_xvfb_wrapper(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc, appdir = root / "proc", root / "squashfs-root"
            proc.mkdir()
            executable = appdir / "usr/bin/UtilityTracker/UtilityTracker"
            executable.parent.mkdir(parents=True)
            executable.touch()
            self._process(proc, 20, 1, "/bin/sh")
            self._process(proc, 21, 20, str(executable))
            self.assertEqual(21, find_application_child(20, appdir, proc))

    def test_rejects_wrapper_pid_when_no_real_application_child_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc, appdir = root / "proc", root / "squashfs-root"
            proc.mkdir()
            self._process(proc, 20, 1, "/bin/sh")
            with self.assertRaisesRegex(RuntimeError, "actual AppImage child"):
                find_application_child(20, appdir, proc)

    def test_rejects_ambiguous_executable_descendants_before_maps_are_inspected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc, appdir = root / "proc", root / "squashfs-root"
            proc.mkdir()
            executable = appdir / "usr/bin/UtilityTracker/UtilityTracker"
            executable.parent.mkdir(parents=True)
            executable.touch()
            self._process(proc, 20, 1, "/bin/sh")
            self._process(proc, 21, 20, str(executable))
            self._process(proc, 22, 20, str(executable))
            with self.assertRaisesRegex(RuntimeError, "exactly one actual AppImage child"):
                find_application_child(20, appdir, proc)

    def test_reported_pid_accepts_wrapper_exec_case(self):
        with tempfile.TemporaryDirectory() as directory:
            root, proc = Path(directory), Path(directory) / "proc"
            proc.mkdir()
            self._process(proc, 20, 1, "/usr/bin/python3")
            ready = root / "ready.log"
            ready.write_text("GUI_READY 20\n")
            self.assertEqual(20, resolve_reported_gui_pid(20, ready, proc))

    def test_reported_pid_accepts_descendant_outside_appimage(self):
        with tempfile.TemporaryDirectory() as directory:
            root, proc = Path(directory), Path(directory) / "proc"
            proc.mkdir()
            self._process(proc, 20, 1, "/bin/sh")
            self._process(proc, 21, 20, "/usr/bin/python3")
            ready = root / "ready.log"
            ready.write_text("GUI_READY 21\n")
            self.assertEqual(21, resolve_reported_gui_pid(20, ready, proc))

    def test_reported_pid_rejects_unrelated_or_dead_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root, proc = Path(directory), Path(directory) / "proc"
            proc.mkdir()
            self._process(proc, 20, 1, "/bin/sh")
            self._process(proc, 21, 1, "/usr/bin/python3")
            ready = root / "ready.log"
            ready.write_text("GUI_READY 21\n")
            with self.assertRaisesRegex(RuntimeError, "not below"):
                resolve_reported_gui_pid(20, ready, proc)
            ready.write_text("GUI_READY 22\n")
            with self.assertRaisesRegex(RuntimeError, "not alive"):
                resolve_reported_gui_pid(20, ready, proc)

    def test_reported_pid_rejects_malformed_or_multiple_markers(self):
        with tempfile.TemporaryDirectory() as directory:
            root, proc = Path(directory), Path(directory) / "proc"
            proc.mkdir()
            self._process(proc, 20, 1, "/bin/sh")
            ready = root / "ready.log"
            for output, error in (("GUI_READY nope\n", "invalid PID"), ("GUI_READY 20\nGUI_READY 20\n", "exactly one")):
                with self.subTest(output=output):
                    ready.write_text(output)
                    with self.assertRaisesRegex(RuntimeError, error):
                        resolve_reported_gui_pid(20, ready, proc)


if __name__ == "__main__":
    unittest.main()
