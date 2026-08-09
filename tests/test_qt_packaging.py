import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from packaging.appimage_process import find_application_child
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
        pins = (ROOT / "packaging/tool-pins.env").read_text(encoding="utf-8")
        self.assertIn("ubuntu-22.04", workflow)
        self.assertIn("windows-2022", workflow)
        self.assertIn("^v[0-9]+\\.[0-9]+\\.[0-9]+$", workflow)
        self.assertIn("retention-days: 14", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("contents: write", workflow)
        self.assertIn("gh release upload", workflow)
        self.assertNotIn("gh release create", workflow.split("release:", 1)[0])
        self.assertIn("source packaging/tool-pins.env", workflow)
        self.assertIn("sha256sum -c", workflow)
        self.assertIn("ubuntu@sha256:0d779ea97881505f5ef0039336ee85edba27519bdba968c284c86ee066a973c8", pins)
        self.assertIn("appimagetool/releases/download/1.9.1/", pins)
        self.assertIn("ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0", pins)
        self.assertIn("8c8c91f762b412a19f4e8d2c4b35afb98f2d7c81", pins)
        action_refs = re.findall(r"^\s*- uses: [^@\s]+@([^\s]+)$", workflow, re.MULTILINE)
        self.assertTrue(action_refs)
        for reference in action_refs:
            self.assertRegex(reference, r"^[0-9a-f]{40}$")

    def test_delivery_scripts_do_not_import_the_gtk_entrypoint(self):
        packaging = ROOT / "packaging"
        text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in packaging.rglob("*")
            if path.suffix in {".py", ".sh"}
        )
        self.assertNotIn("from app import", text)
        self.assertNotIn("import app", text)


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


if __name__ == "__main__":
    unittest.main()
