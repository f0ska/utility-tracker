import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qt_delivery import build_linux_layout, build_windows
from qt_delivery.appimage_process import (
    find_application_child,
    resolve_reported_gui_pid,
)
from qt_packaging import distribution_files, resource_path

ROOT = Path(__file__).resolve().parents[1]
QUALITY_DIFF = ROOT / "qt_delivery/verify_quality_diff.sh"


def _pyinstaller_positionals(command: list[str]) -> list[str]:
    """Extract positional operands after parsing the builder's known CLI options."""
    flags = {"--noconfirm", "--clean", "--onedir"}
    options = {"--name", "--add-data", "--collect-data"}
    positionals = []
    arguments = iter(command[3:])
    for argument in arguments:
        if argument in flags:
            continue
        if argument in options:
            next(arguments)
            continue
        positionals.append(argument)
    return positionals


class QualityDiffScriptTests(unittest.TestCase):
    def _git(self, repository, *args):
        return subprocess.run(
            ["git", *args], cwd=repository, check=True, text=True,
            capture_output=True,
        ).stdout.strip()

    def _repository(self, base_whitespace=False):
        directory = tempfile.TemporaryDirectory()
        root = Path(directory.name)
        repository, remote = root / "repository", root / "remote.git"
        self._git(root, "init", "-b", "main", str(repository))
        self._git(repository, "config", "user.email", "tests@example.invalid")
        self._git(repository, "config", "user.name", "Quality Tests")
        (repository / "tracked.txt").write_text("base \n" if base_whitespace else "base\n")
        self._git(repository, "add", "tracked.txt")
        self._git(repository, "commit", "-m", "base")
        self._git(root, "init", "--bare", str(remote))
        self._git(repository, "remote", "add", "origin", str(remote))
        self._git(repository, "push", "-u", "origin", "main")
        return directory, repository

    def _run(self, repository, event, pr_base="", push_before=""):
        environment = os.environ | {
            "QUALITY_EVENT_NAME": event,
            "QUALITY_PR_BASE_SHA": pr_base,
            "QUALITY_PUSH_BEFORE_SHA": push_before,
            "QUALITY_DEFAULT_BRANCH": "main",
        }
        return subprocess.run(
            ["bash", str(QUALITY_DIFF)], cwd=repository, text=True,
            capture_output=True, env=environment,
        )

    def _commit(self, repository, content, message):
        (repository / "tracked.txt").write_text(content)
        self._git(repository, "add", "tracked.txt")
        self._git(
            repository,
            "-c", "user.email=tests@example.invalid",
            "-c", "user.name=Quality Tests",
            "commit", "-m", message,
        )

    def test_pull_request_range_catches_introduced_whitespace(self):
        directory, repository = self._repository()
        self.addCleanup(directory.cleanup)
        base = self._git(repository, "rev-parse", "origin/main")
        self._git(repository, "checkout", "-b", "feature")
        self._commit(repository, "feature \n", "introduce whitespace")
        result = self._run(repository, "pull_request", pr_base=base)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("trailing whitespace", result.stdout)

    def test_push_range_catches_whitespace_across_multiple_commits(self):
        directory, repository = self._repository()
        self.addCleanup(directory.cleanup)
        before = self._git(repository, "rev-parse", "origin/main")
        self._commit(repository, "first\n", "first")
        self._commit(repository, "second \n", "introduce whitespace")
        result = self._run(repository, "push", push_before=before)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("trailing whitespace", result.stdout)

    def test_long_lived_branch_push_uses_before_instead_of_default_branch(self):
        directory, repository = self._repository()
        self.addCleanup(directory.cleanup)
        self._git(repository, "checkout", "-b", "feature")
        self._commit(repository, "old branch whitespace \n", "old branch state")
        before = self._git(repository, "rev-parse", "HEAD")
        self._commit(repository, "new branch state\n", "new branch state")
        self.assertEqual(0, self._run(repository, "push", push_before=before).returncode)
        self._commit(repository, "new branch whitespace \n", "introduce whitespace")
        result = self._run(repository, "push", push_before=before)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("trailing whitespace", result.stdout)

    def test_missing_local_push_before_is_fetched_then_compared_exactly(self):
        directory, repository = self._repository()
        self.addCleanup(directory.cleanup)
        self._commit(repository, "old whitespace \n", "old state")
        before = self._git(repository, "rev-parse", "HEAD")
        self._git(repository, "push", "origin", "main")
        self._commit(repository, "new clean state\n", "new state")
        self._git(repository, "push", "origin", "main")
        clone = Path(directory.name) / "shallow"
        remote = f"file://{self._git(repository, 'remote', 'get-url', 'origin')}"
        self._git(directory.name, "clone", "--depth", "1", "--branch", "main", remote, str(clone))
        self.assertNotEqual(0, subprocess.run(
            ["git", "cat-file", "-e", f"{before}^{{commit}}"], cwd=clone,
            capture_output=True,
        ).returncode)
        self.assertEqual(0, self._run(clone, "push", push_before=before).returncode)
        self._git(clone, "cat-file", "-e", f"{before}^{{commit}}")
        self._commit(clone, "new whitespace \n", "introduce whitespace")
        result = self._run(clone, "push", push_before=before)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("trailing whitespace", result.stdout)

    def test_created_branch_uses_default_merge_base_not_preexisting_base_whitespace(self):
        directory, repository = self._repository(base_whitespace=True)
        self.addCleanup(directory.cleanup)
        self._git(repository, "checkout", "-b", "feature")
        self.assertEqual(0, self._run(repository, "push", push_before="0" * 40).returncode)
        self._commit(repository, "feature \n", "introduce branch whitespace")
        result = self._run(repository, "push", push_before="0" * 40)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("trailing whitespace", result.stdout)

    def test_created_tag_uses_default_merge_base_and_rejects_tag_side_whitespace(self):
        directory, repository = self._repository(base_whitespace=True)
        self.addCleanup(directory.cleanup)
        self._git(repository, "checkout", "-b", "release")
        self._git(repository, "tag", "v1.0.0")
        self.assertEqual(0, self._run(repository, "push", push_before="0" * 40).returncode)
        self._commit(repository, "tag whitespace \n", "release change")
        self._git(repository, "tag", "v1.0.1")
        result = self._run(repository, "push", push_before="0" * 40)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("trailing whitespace", result.stdout)

    def test_unresolvable_push_before_fails_closed(self):
        directory, repository = self._repository()
        self.addCleanup(directory.cleanup)
        result = self._run(repository, "push", push_before="1" * 40)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Unable to resolve push before commit", result.stderr)


class QtPackagingInventoryTests(unittest.TestCase):
    def test_windows_build_declares_and_collects_tzdata(self):
        requirements = (ROOT / "requirements-qt.txt").read_text(encoding="utf-8")
        build = (ROOT / "qt_delivery/build_windows.py").read_text(encoding="utf-8")
        self.assertIn("tzdata==2026.3", requirements)
        self.assertIn('"--collect-data", "tzdata"', build)
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("tzdata", notices)
        self.assertIn("timezone data", notices)

    def test_source_inventory_names_only_tracked_delivery_material(self):
        inventory = distribution_files(ROOT)
        self.assertEqual(ROOT / "icon.svg", inventory.icon)
        self.assertEqual(ROOT / "LICENSE", inventory.license)
        self.assertTrue(inventory.license.is_file())
        self.assertEqual(ROOT / "THIRD_PARTY_NOTICES.md", inventory.third_party_notices)
        self.assertEqual(
            (ROOT / "app_qt.py", ROOT / "db_migrations.py"),
            inventory.runtime_sources,
        )

    def test_frozen_resource_path_uses_pyinstaller_bundle_root(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(
            sys, "_MEIPASS", "/bundle", create=True
        ):
            self.assertEqual(Path("/bundle/icon.svg"), resource_path("icon.svg"))

    def test_copied_frozen_bundle_retains_every_icon_and_notice(self):
        import shutil

        from PySide6.QtSvg import QSvgRenderer

        from presentation.sidebar_icons import CONTROL_ICONS, SIDEBAR_ICONS
        from qt_delivery.package_common import require_delivery_material
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory)
            for name in ("icon.svg", "LICENSE", "THIRD_PARTY_NOTICES.md"):
                shutil.copy2(ROOT / name, bundle / name)
            shutil.copytree(ROOT / "assets", bundle / "assets")
            require_delivery_material(bundle)
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", directory, create=True):
                for relative in (*SIDEBAR_ICONS.values(), *CONTROL_ICONS):
                    data = resource_path(relative).read_bytes().replace(b'currentColor', b'#123456')
                    self.assertTrue(QSvgRenderer(data).isValid())
            for relative in [
                *SIDEBAR_ICONS.values(), "assets/icons/lucide/LICENSE", "assets/icons/lucide/PROVENANCE.md",
                *CONTROL_ICONS, "assets/icons/adwaita/LICENSE", "assets/icons/adwaita/PROVENANCE.md",
                "assets/logo-light.svg", "assets/logo-dark.svg",
            ]:
                target = bundle / relative
                data = target.read_bytes()
                target.unlink()
                with self.assertRaises(RuntimeError):
                    require_delivery_material(bundle)
                target.write_bytes(data)
        previous = Path.cwd()
        try:
            os.chdir(tempfile.gettempdir())
            self.assertTrue(resource_path("assets/icons/lucide/history-symbolic.svg").is_file())
        finally:
            os.chdir(previous)

    def test_resource_path_rejects_parent_escape(self):
        with self.assertRaises(ValueError):
            resource_path("../utility_tracker.db")


class QtPackagingWorkflowTests(unittest.TestCase):
    def test_quality_job_provisions_system_gui_bindings_and_precedes_build(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        quality = workflow.split("  quality:", 1)[1].split("\n  build:", 1)[0]
        self.assertIn("runs-on: ubuntu-24.04", quality)
        self.assertNotIn("actions/setup-python", quality)
        quality_checkout = quality.split(
            "uses: actions/checkout@08c6903cd8c0fde910a37f88322edcfb5dd907a8", 1
        )[1].split("      - name: Install system GUI requirements", 1)[0]
        self.assertRegex(quality_checkout, r"with:\n\s+fetch-depth: 0")
        self.assertIn("python3-venv python3-packaging python3-gi python3-gi-cairo gir1.2-gtk-4.0 libegl1 libgtk-4-1 xvfb xauth", quality)
        self.assertIn("python3 -m venv --system-site-packages .venv", quality)
        self.assertIn("requirements-dev.txt", quality)
        self.assertIn("requirements-qt.txt", quality)
        self.assertIn("import gi", quality)
        self.assertIn("gi.require_version('Gtk', '4.0')", quality)
        self.assertIn("from PySide6 import QtCore", quality)
        self.assertIn("unittest discover -s tests -p 'test_*.py'", quality)
        self.assertIn("qt_*_conformance.py", quality)
        self.assertIn("gtk_*_conformance.py", quality)
        self.assertIn("xvfb-run -a", quality)
        self.assertIn("basedpyright", quality)
        self.assertIn("ruff", quality)
        self.assertIn("compileall", quality)
        static_checks = quality.split("      - name: Run static checks", 1)[1]
        self.assertIn("EVENT_NAME: ${{ github.event_name }}", static_checks)
        self.assertIn("PR_BASE_SHA: ${{ github.event.pull_request.base.sha }}", static_checks)
        self.assertIn("PUSH_BEFORE_SHA: ${{ github.event.before }}", static_checks)
        self.assertIn("DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}", static_checks)
        self.assertIn("bash qt_delivery/verify_quality_diff.sh", static_checks)
        self.assertNotIn("continue-on-error", quality)
        self.assertNotIn("if: ${{ false }}", quality)
        build = workflow.split("  build:", 1)[1].split("\n  release-gate:", 1)[0]
        self.assertIn("needs: quality", build)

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

    def test_all_production_python_sources_do_not_import_the_gtk_entrypoint(self):
        """Static imports are covered; dynamic imports remain a runtime boundary."""
        package_roots = (
            "adapters", "application", "composition", "core", "presentation", "gtk_ui", "qt_ui",
            "qt_delivery",
        )
        closure = set(ROOT.glob("*.py"))
        for name in package_roots:
            with self.subTest(package_root=name):
                package_root = ROOT / name
                self.assertTrue(package_root.is_dir())
                closure.update(package_root.rglob("*.py"))
        closure.discard(ROOT / "app_gtk.py")
        gtk_imports = []
        for path in sorted(closure):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    gtk_imports.extend(
                        f"{path.relative_to(ROOT)}:{alias.name}"
                        for alias in node.names
                        if alias.name == "app_gtk"
                    )
                elif isinstance(node, ast.ImportFrom) and node.module == "app_gtk":
                    gtk_imports.append(f"{path.relative_to(ROOT)}:from app_gtk")
        self.assertEqual([], gtk_imports)

    def test_renamed_entrypoints_exist_and_retired_entrypoints_do_not(self):
        for name in ("app_gtk.py", "app_qt.py"):
            with self.subTest(name=name):
                self.assertTrue((ROOT / name).is_file())
        for name in ("app.py", "qt_app.py"):
            with self.subTest(name=name):
                self.assertFalse((ROOT / name).exists())

    def test_native_builds_feed_exactly_one_qt_entrypoint_to_pyinstaller(self):
        cases = (
            (build_linux_layout, True),
            (build_windows, False),
        )
        for module, has_followup in cases:
            with self.subTest(module=module.__name__):
                commands = []

                def run(command, **kwargs):
                    commands.append(command)

                with tempfile.TemporaryDirectory() as directory:
                    temporary = Path(directory)
                    appdir = temporary / "AppDir"
                    appdir.mkdir()
                    with (
                        patch.object(module, "APPDIR", appdir, create=True),
                        patch.object(module, "DIST", temporary / "dist"),
                        patch.object(module, "require_delivery_material"),
                        patch.object(module, "distribution_files", return_value=distribution_files(ROOT)),
                        patch.object(module.subprocess, "run", side_effect=run),
                        patch.object(module.shutil, "rmtree"),
                        patch.object(module.shutil, "copytree"),
                        patch.object(module.shutil, "copy2"),
                        patch.object(module.shutil, "make_archive", create=True),
                        patch.object(module, "copy_pyside_licenses"),
                        patch.object(module, "remove_optional_gtk3_platformtheme", create=True),
                    ):
                        module.main()
                self.assertEqual(
                    [sys.executable, "-m", "PyInstaller"], commands[0][:3]
                )
                self.assertEqual(
                    [str(module.ROOT / "app_qt.py")],
                    _pyinstaller_positionals(commands[0]),
                )
                self.assertIn(f"{ROOT / 'assets/icons/lucide'}{os.pathsep}assets/icons/lucide", commands[0])
                self.assertIn(f"{ROOT / 'assets/icons/adwaita'}{os.pathsep}assets/icons/adwaita", commands[0])
                for logo in ("logo-light.svg", "logo-dark.svg"):
                    self.assertIn(f"{ROOT / 'assets' / logo}{os.pathsep}assets", commands[0])
                self.assertEqual(2 if has_followup else 1, len(commands))
                if has_followup:
                    self.assertEqual(
                        [sys.executable, "-m", "qt_delivery.bundle_linux_dependencies"],
                        commands[1],
                    )

    def test_gui_probe_uses_qapplication_and_timer_readiness_not_lock_probe(self):
        source = (ROOT / "app_qt.py").read_text(encoding="utf-8")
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
import importlib.metadata
import pathlib
import packaging
import packaging.requirements
import qt_delivery

root = pathlib.Path.cwd().resolve()
external = pathlib.Path(packaging.__file__).resolve()
delivery = pathlib.Path(qt_delivery.__file__).resolve()
installed = pathlib.Path(
    importlib.metadata.distribution("packaging").locate_file("packaging/__init__.py")
).resolve()
assert external == installed
assert external != root / "packaging" / "__init__.py"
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
        windows_verifier = (ROOT / "qt_delivery/verify_windows_lock.py").read_text(encoding="utf-8")
        self.assertIn('"--timezone-probe"', windows_verifier)
        self.assertLess(
            windows_verifier.index("_verify_timezone(executable, environment)"),
            windows_verifier.index("holder = _start(executable, environment, 30)"),
        )
        app = (ROOT / "app_qt.py").read_text(encoding="utf-8")
        self.assertIn('"--timezone-probe"', app)
        self.assertIn("if parsed.timezone_probe:\n        kyiv_clock()\n        return 0", app)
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
