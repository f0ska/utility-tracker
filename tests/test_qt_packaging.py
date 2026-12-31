import ast
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from qt_delivery.appimage_process import (
    resolve_reported_gui_pid,
)
from qt_packaging import distribution_files, resource_path

ROOT = Path(__file__).resolve().parents[1]
QUALITY_DIFF = ROOT / "qt_delivery/verify_quality_diff.sh"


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
    def test_source_inventory_names_only_tracked_delivery_material(self):
        inventory = distribution_files(ROOT)
        self.assertEqual(ROOT / "assets/icon-light.svg", inventory.icon)
        self.assertEqual(ROOT / "assets/icon-light.ico", inventory.windows_icon)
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
            self.assertEqual(Path("/bundle/assets/icon-light.svg"), resource_path("assets/icon-light.svg"))

    def test_copied_frozen_bundle_retains_every_icon_and_notice(self):
        import shutil

        from PySide6.QtSvg import QSvgRenderer

        from presentation.sidebar_icons import CONTROL_ICONS, SIDEBAR_ICONS
        from qt_delivery.package_common import require_delivery_material
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory)
            for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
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
                "assets/logo-light.svg", "assets/logo-dark.svg", "assets/icon-light.svg", "assets/icon-light.ico",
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
        quality = workflow.split("  quality:", 1)[1].split("\n  release-gate:", 1)[0]
        self.assertIn("runs-on: ubuntu-24.04", quality)
        self.assertNotIn("actions/setup-python", workflow)
        quality_checkout = quality.split(
            "uses: actions/checkout@08c6903cd8c0fde910a37f88322edcfb5dd907a8", 1
        )[1].split("      - name: Install system GUI requirements", 1)[0]
        self.assertRegex(quality_checkout, r"with:\n\s+fetch-depth: 0")
        self.assertIn("python3-venv python3-packaging python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 libegl1 libgtk-4-1 ", quality)
        self.assertIn("python3 -m venv --system-site-packages .venv", quality)
        install = quality.split("      - name: Create test environment", 1)[1].split("      - name:", 1)[0]
        self.assertLess(
            install.index("pip install --require-hashes -r qt_delivery/build-requirements.txt"),
            install.index("pip install -r requirements-dev.txt"),
        )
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
        build = workflow.split("  build:", 1)[1].split("\n  release:", 1)[0]
        self.assertIn("needs: [quality, release-gate]", build)
        self.assertIn("needs: [build, release-gate]", workflow.split("\n  release:", 1)[1])

    def test_release_gate_accepts_only_an_exact_version_tag(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        gate = workflow.split("\n  release-gate:", 1)[1].split("\n  build:", 1)[0]
        for name, value in (("REF", "ref_name"), ("REF_TYPE", "ref_type"), ("EVENT", "event_name")):
            self.assertIn(f"{name}: ${{{{ github.{value} }}}}\n", gate)
        script = textwrap.dedent(gate.split("run: |\n", 1)[1])
        for event, kind, name, expected in (
            ("push", "tag", "v1.2.3", "true"), ("push", "tag", "v10.20.30", "true"),
            ("push", "branch", "v1.2.3", "false"), ("push", "tag", "v1.2.3-rc1", "false"),
            ("push", "tag", "v1.2", "false"), ("push", "tag", "v1x2x3", "false"),
            ("push", "tag", "v0.0.1", "true"), ("push", "tag", "v01.2.3", "false"),
            ("pull_request", "branch", "7/merge", "false"), ("pull_request", "tag", "v1.2.3", "false"),
        ):
            with self.subTest(event=event, kind=kind, name=name), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "output"
                subprocess.run(["bash", "-e", "-c", script], check=True, env=os.environ | {
                    "EVENT": event, "REF_TYPE": kind, "REF": name, "GITHUB_OUTPUT": str(output),
                })
                self.assertEqual(f"exact-version={expected}\n", output.read_text(encoding="utf-8"))

    def test_only_the_build_steps_get_the_google_client_of_a_push_and_the_release_tag(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        steps = [step for step in workflow.split("\n      - ") if "GOOGLE_OAUTH_CLIENT" in step]
        self.assertEqual(
            ["name: Build Windows portable ZIP", "name: Build AppImage on Ubuntu 22.04 glibc baseline"],
            [step.splitlines()[0] for step in steps],
        )
        for step in steps:
            self.assertIn(
                "GOOGLE_OAUTH_CLIENT: ${{ github.event_name == 'push' && secrets.GOOGLE_OAUTH_CLIENT || '' }}\n", step,
            )
            self.assertIn(
                "GOOGLE_OAUTH_CLIENT_REQUIRED: ${{ needs.release-gate.outputs.exact-version }}\n", step,
            )
            self.assertIn(
                "RELEASE_TAG: ${{ needs.release-gate.outputs.exact-version == 'true' && github.ref_name || '' }}\n", step,
            )
        self.assertIn('-e GOOGLE_OAUTH_CLIENT -e GOOGLE_OAUTH_CLIENT_REQUIRED -e RELEASE_TAG "$UBUNTU_2204_IMAGE"', steps[1])

    def test_workflow_uses_native_matrix_and_exact_release_gate(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        pins = (ROOT / "qt_delivery/tool-pins.env").read_text(encoding="utf-8")
        self.assertIn("ubuntu-22.04", workflow)
        self.assertIn("windows-2022", workflow)
        self.assertIn("retention-days: 14", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("contents: write", workflow)
        self.assertEqual(2, workflow.count("          overwrite: true\n"))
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
        for name in ("APPIMAGETOOL", "APPIMAGE_RUNTIME", "LINUX_PYTHON"):
            self.assertIn(f'download "${name}_URL" "${name}_SHA256"', build_section)
            self.assertRegex(pins, rf"(?m)^{name}_URL=https://\S+\n{name}_SHA256=[0-9a-f]{{64}}$")
        requirements = (ROOT / "qt_delivery/build-requirements.txt").read_text(encoding="utf-8")
        version = re.search(r"(?m)^VPK_VERSION=(\S+)\nVPK_URL=https://\S+\nVPK_SHA256=[0-9a-f]{64}$", pins)
        assert version is not None
        self.assertIn(f"\nvelopack=={version[1]} ; sys_platform == 'win32' ", requirements)
        self.assertRegex(pins, r"(?m)^WINDOWS_PYTHON_URL=https://\S+\nWINDOWS_PYTHON_SHA256=[0-9a-f]{64}$")
        self.assertEqual(3, workflow.count("--require-hashes -r qt_delivery/build-requirements.txt"))
        self.assertEqual(2, workflow.count("-m qt_delivery.verify_notices"))
        self.assertIn("-m qt_delivery.verify_notices --appimage", build_section)
        self.assertEqual(1, workflow.count("--appimage "))
        self.assertIn('"$PWD:/work:rw"', build_section)
        self.assertIn("apt-get update", build_section)
        self.assertNotIn("python3-dev", build_section)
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
        self.assertIn("test ! -e /usr/share/zoneinfo", smoke_section)
        self.assertIn("--timezone-probe", smoke_section)
        self.assertNotIn("docker build", build_section + smoke_section)
        self.assertNotIn("--target", build_section + smoke_section)
        self.assertNotIn("utilitytracker-qt-", build_section + smoke_section)
        expected_action_pins = {
            "actions/checkout": ("v5.0.0", "08c6903cd8c0fde910a37f88322edcfb5dd907a8"),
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

    def test_runtime_source_archive_has_every_pinned_source(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        step = workflow.split("- name: Collect the sources of the AppImage runtime\n", 1)[1].split("\n      - name:", 1)[0]
        script = textwrap.dedent(step.split("run: |\n", 1)[1])
        pins = (ROOT / "qt_delivery/tool-pins.env").read_text(encoding="utf-8")
        urls = re.findall(r"^(\w+)_SOURCE_URL=(.+)$", pins, re.MULTILINE)
        self.assertLessEqual({"LIBFUSE", "TYPE2_RUNTIME"}, {name for name, _url in urls})
        # The stub writes the requested address, so the pins below are the hashes of the addresses.
        stub = "#!/usr/bin/env bash\nprintf '%s' \"${@: -3:1}\" > \"${@: -1}\"\n"
        for changed in (None, "LIBFUSE"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "qt_delivery").mkdir()
                (root / "qt_delivery/tool-pins.env").write_text("".join(
                    f"{name}_SOURCE_URL={url}\n"
                    f"{name}_SOURCE_SHA256={sha256(b'other' if name == changed else url.encode()).hexdigest()}\n"
                    for name, url in urls
                ), encoding="utf-8")
                (root / "curl").write_text(stub, encoding="utf-8")
                (root / "curl").chmod(0o755)
                completed = subprocess.run(
                    ["bash", "-e", "-c", script], cwd=root, text=True, capture_output=True,
                    env=os.environ | {"PATH": f"{root}:{os.environ['PATH']}", "RUNNER_TEMP": str(root / "temp")},
                )
                archive = root / "dist/UtilityTracker-appimage-runtime-sources.tar.gz"
                self.assertEqual(changed is None, completed.returncode == 0, completed.stderr)
                self.assertEqual(changed is None, archive.exists())
                if changed is None:
                    with tarfile.open(archive) as sources:
                        files = [sources.extractfile(member) for member in sources if member.isfile()]
                        contents = sorted(file.read().decode() for file in files if file is not None)
                    self.assertEqual(sorted(url for _name, url in urls), contents)

    def test_release_job_only_publishes_complete_packages_of_the_built_commit(self):
        workflow = (ROOT / ".github/workflows/qt-delivery.yml").read_text(encoding="utf-8")
        job = workflow.split("\n  release:", 1)[1]
        for line in (
            "if: needs.release-gate.outputs.exact-version == 'true'",
            "GH_REPO: ${{ github.repository }}", "TAG: ${{ github.ref_name }}", "BUILT_COMMIT: ${{ github.sha }}",
        ):
            self.assertIn(f" {line}\n", job)
        script = textwrap.dedent(job.split("run: |\n", 1)[1])
        # Like the real gh: the second page only with --paginate, and a failing page after the earlier ones.
        stub = """#!/usr/bin/env bash
printf '%s\\n' "${*//$'\\n'/ }" >> "$CALLS"
case "$*" in
  "api "*"/releases?"*)
    printf '%s' "$FIRST_PAGE"
    [[ " $* " != *" --paginate "* ]] || { printf '%s' "$SECOND_PAGE"; exit "$LIST_STATUS"; } ;;
  "api repos/{owner}/{repo}/commits/refs/tags/v1.2.3 --jq .sha")
    if [ -f "$CREATED" ]; then TAG_COMMIT="${AFTER_UPLOAD:-$TAG_COMMIT}"; fi
    printf '%s\\n' "$TAG_COMMIT"; exit "$TAG_STATUS" ;;
  "release create "*)
    for file in "${@: -6}"; do [ -f "$file" ] || exit 1; done
    touch "$CREATED"; exit "$CREATE_STATUS" ;;
  "release edit "*) exit "$EDIT_STATUS" ;;
  *) exit 64 ;;
esac
"""
        files = [f"release-artifacts/utilitytracker-{name}" for name in (
            "windows/UtilityTracker-Setup.exe", "windows/UtilityTracker-windows-portable.zip",
            "windows/UtilityTrackerApp-1.2.3-full.nupkg", "windows/releases.win.json",
            "linux/UtilityTracker-x86_64.AppImage", "linux/UtilityTracker-appimage-runtime-sources.tar.gz",
        )]
        download = "https://github.com/owner/app/releases/download/v1.2.3/"
        # The packages with their platform, then the sources that the LGPL notice names.
        links = [(platform, label, download + name) for platform, label, name in (
            ("Windows", "інсталятор", "UtilityTracker-Setup.exe"),
            ("Windows без встановлення", "ZIP-архів", "UtilityTracker-windows-portable.zip"),
            ("Linux", "AppImage", "UtilityTracker-x86_64.AppImage"),
            ("", "UtilityTracker-appimage-runtime-sources.tar.gz", "UtilityTracker-appimage-runtime-sources.tar.gz"),
        )]
        remedy = "delete the draft and re-run this job"
        for name, changes, message, created in (
            ("no release", {}, "", True),
            ("invalid tags", {"SECOND_PAGE": "v09.0.0 published\nv1000000000.0.0 published\n"}, "", True),
            ("older patch", {"SECOND_PAGE": "v1.2.10 published\n"}, "", True),
            ("prerelease", {"FIRST_PAGE": "v1.2.3 prerelease\n"}, "published release already", False),
            ("moved during upload", {"AFTER_UPLOAD": "c" * 40}, "c" * 40, True),
            ("publication failed", {"EDIT_STATUS": "1"}, "confirm publication", True),
            ("draft", {"FIRST_PAGE": "v1.2.3 draft\n"}, remedy, False),
            ("published", {"FIRST_PAGE": "v1.2.3 published\n"}, "published release already has the tag", False),
            ("draft on a later page", {"SECOND_PAGE": "v1.2.3 draft\n"}, remedy, False),
            ("published on a later page", {"SECOND_PAGE": "v1.2.3 published\n"}, "published release already", False),
            ("listing fails after a page", {"LIST_STATUS": "1"}, "could not be listed", False),
            ("moved tag", {"TAG_COMMIT": "b" * 40}, "b" * 40, False),
            ("failed tag request", {"TAG_STATUS": "1"}, "could not be read", False),
            *((f"without {Path(file).name}", {"MISSING": file}, f"{Path(file).name} was not built", False) for file in files),
            ("failed upload", {"CREATE_STATUS": "1"}, remedy, True),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "gh").write_text(stub, encoding="utf-8")
                (root / "gh").chmod(0o755)
                for file in set(files) - {changes.get("MISSING")}:
                    (root / file).parent.mkdir(parents=True, exist_ok=True)
                    (root / file).touch()
                completed = subprocess.run(
                    ["bash", "-e", "-c", script], cwd=root, text=True, capture_output=True,
                    env=os.environ | {
                        "PATH": f"{root}:{os.environ['PATH']}", "CALLS": str(root / "calls"),
                        "CREATED": str(root / "created"), "TAG": "v1.2.3", "BUILT_COMMIT": "a" * 40,
                        "GH_REPO": "owner/app",
                        "FIRST_PAGE": "v1.2.2 published\nv1.2.30 draft\n", "SECOND_PAGE": "v1.0.0 published\n",
                        "LIST_STATUS": "0", "TAG_COMMIT": "a" * 40, "TAG_STATUS": "0", "CREATE_STATUS": "0",
                        "EDIT_STATUS": "0", "AFTER_UPLOAD": "",
                    } | changes,
                )
                self.assertEqual(name in ("no release", "invalid tags", "older patch"), completed.returncode == 0, completed.stderr)
                self.assertIn(message.lower(), completed.stdout.lower())
                self.assertEqual(created, (root / "created").exists())
                changing = [
                    call for call in (root / "calls").read_text(encoding="utf-8").splitlines()
                    if not call.startswith("api ")
                ]
                publish = created and name not in ("failed upload", "moved during upload")
                self.assertEqual(int(created) + int(publish), len(changing))
                if publish:
                    latest = "false" if name == "older patch" else "true"
                    self.assertEqual(f"release edit v1.2.3 --draft=false --latest={latest}", changing[1])
                if created:
                    call = changing[0]
                    self.assertTrue(call.startswith("release create v1.2.3 --draft --verify-tag --generate-notes --notes "))
                    self.assertTrue(call.endswith(" " + " ".join(files)))
                    self.assertEqual(links, re.findall(r"(?:\*\*([^*]+):\*\* )?\[([^]]*)\]\(([^)]*)\)", call))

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
            windows_verifier.index("holder.wait_database()"),
        )
        app = (ROOT / "app_qt.py").read_text(encoding="utf-8")
        self.assertIn('"--timezone-probe"', app)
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
