"""Isolation, reopening and content of the fictional demo workspace."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from application.desktop.contract import StatusTone
from composition import build_desktop_application
from composition.demo_content import write_demo_database

ROOT = Path(__file__).resolve().parents[1]
# Observe the launch in place of starting a desktop, inside the environment it would inherit.
LAUNCH = """
import json, os, sys
import demo_workspace

def observe(executable, arguments):
    print(json.dumps({"arguments": arguments, "environment": dict(os.environ)}), flush=True)
    if os.environ.get("HOLD_DEMO"):
        sys.stdin.read()
    raise SystemExit(0)

os.execv = observe
raise SystemExit(demo_workspace.main(sys.argv[1:]))
"""
RESTORE = """
import sys
from pathlib import Path
from adapters.sqlite_backups import SQLiteBackups
from database_safety import DatabaseWriterLock

registry = SQLiteBackups()
selection = registry.select(Path(sys.argv[1]), None)
restored = registry.bind(selection).prepare_restore(selection.path)
with registry.launch_guard(), DatabaseWriterLock(selection.path), DatabaseWriterLock(restored.path):
    print(registry.commit_switch(selection, restored).path)
"""


@unittest.skipUnless(os.name == "posix", "The demo uses POSIX directory locks")
class DemoWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "tmp" / "utilitytracker-demo"
        self.workspace.parent.mkdir()
        self.outside = self.root / "outside"
        self.environment = os.environ | {
            "HOME": str(self.outside), "TMPDIR": str(self.workspace.parent),
            "XDG_DATA_HOME": str(self.outside), "XDG_STATE_HOME": str(self.outside),
            "XDG_CONFIG_HOME": str(self.outside), "PYTHONPATH": str(ROOT),
        }

    def run_script(self, script, *arguments, environment=None):
        return subprocess.run(
            [sys.executable, "-c", script, *arguments], cwd=ROOT, capture_output=True, text=True,
            env=environment or self.environment,
        )

    def launch(self, *arguments):
        result = self.run_script(LAUNCH, *arguments)
        self.assertEqual(0, result.returncode, result.stderr)
        observed = json.loads(result.stdout)
        self.assertEqual("--database", observed["arguments"][-2])
        return Path(observed["arguments"][-1]), observed["environment"]

    def test_reopening_follows_the_restored_database_until_recreated(self):
        initial, environment = self.launch()
        self.assertEqual(0o700, self.workspace.stat().st_mode & 0o777)
        self.assertTrue(initial.is_relative_to(self.workspace))
        for variable in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
            self.assertTrue(Path(environment[variable]).is_relative_to(self.workspace))
        self.assertFalse(self.outside.exists())

        before = initial.read_bytes()
        self.assertEqual(initial, self.launch()[0])
        self.assertEqual(before, initial.read_bytes())
        for option, script in ((), "app_gtk.py"), (("--qt",), "app_qt.py"):
            command = json.loads(self.run_script(LAUNCH, *option).stdout)["arguments"]
            self.assertEqual([script, str(initial)], [Path(command[1]).name, command[-1]])
            self.assertEqual(option == ("--qt",), "--local-database" in command)

        restore = self.run_script(RESTORE, str(initial), environment=environment)
        self.assertEqual(0, restore.returncode, restore.stderr)
        restored = Path(restore.stdout.strip())
        self.assertEqual(restored, self.launch()[0])

        neighbour = self.workspace.parent / "neighbour"
        neighbour.mkdir()
        (neighbour / "kept").touch()
        (self.workspace / "link").symlink_to(neighbour)
        self.assertEqual(initial, self.launch("--recreate")[0])
        self.assertFalse(restored.exists())
        self.assertTrue((neighbour / "kept").exists())

    def test_open_workspace_is_neither_reopened_nor_recreated(self):
        with subprocess.Popen(
            [sys.executable, "-c", LAUNCH], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, env=self.environment | {"HOLD_DEMO": "1"},
        ) as running:
            assert running.stdout is not None and running.stdin is not None
            database = Path(json.loads(running.stdout.readline())["arguments"][-1])
            before = database.read_bytes()
            for arguments in ((), ("--recreate",)):
                result = self.run_script(LAUNCH, *arguments)
                self.assertEqual(1, result.returncode)
                self.assertIn("вже відкрито", result.stderr)
            self.assertEqual(before, database.read_bytes())
            running.stdin.close()
        self.launch("--recreate")

    def test_symlinked_workspace_is_refused(self):
        target = self.root / "target"
        target.mkdir()
        (target / "kept").touch()
        self.workspace.symlink_to(target)
        self.assertEqual(1, self.run_script(LAUNCH, "--recreate").returncode)
        self.assertEqual([target / "kept"], list(target.iterdir()))


class DemoContentTests(unittest.TestCase):
    def test_history_ends_before_the_current_month_with_one_unpaid_month(self):
        now = datetime(2026, 12, 25)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "demo.sqlite3"
            write_demo_database(database, now)
            workflows = build_desktop_application(database=database, clock=lambda: now).workflows
            history = workflows.history()
            self.assertEqual(
                ["2026-11", "2026-10", "2026-09", "2026-08", "2026-07", "2026-06"],
                [period.period for period in history.periods],
            )
            for period in history.periods:
                self.assertEqual(4, len(period.services))
                self.assertEqual(
                    {period.period == "2026-11"},
                    {service.tone is StatusTone.UNPAID for service in period.services},
                )
            changed = next(
                tab for tab in workflows.details("2026-09").utilities if tab.title == "Водопостачання"
            )
            # 9 cubic metres split equally by the change on the 16th: 4.5 * (20 + 24 + 15 + 18).
            self.assertEqual((("Розраховано", "346.50 грн"), ("Нараховано", "346.50 грн")), changed.totals)
