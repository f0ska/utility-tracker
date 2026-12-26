"""Python warnings in a process that keeps the application log."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GTK_SUITE_FILTER = "error,ignore:::gi.overrides,ignore::DeprecationWarning:gi.events"
WARN = 'import warnings\nwarnings.warn("{} is deprecated", DeprecationWarning, stacklevel=1)\n'
PROCESS = """
import json, warnings
from pathlib import Path
from app_logging import get_log_status, setup_logging

setup_logging()
import gi.overrides
import gi.events
library = get_log_status()["warning_count"]
warnings.warn("application call is deprecated", DeprecationWarning)
status = get_log_status()
print(json.dumps([library, status["warning_count"], Path(status["log_path"]).read_text(encoding="utf-8")]))
"""


class WarningLogTests(unittest.TestCase):
    def run_process(self, **filters):
        with tempfile.TemporaryDirectory() as directory:
            # Stand in for PyGObject, whose warnings depend on its version and on Python.
            library = Path(directory) / "gi"
            (library / "overrides").mkdir(parents=True)
            (library / "__init__.py").touch()
            (library / "overrides" / "__init__.py").write_text(WARN.format("override"), encoding="utf-8")
            (library / "events.py").write_text(WARN.format("event loop"), encoding="utf-8")
            environment = os.environ | {
                "HOME": directory, "XDG_STATE_HOME": directory, "LOCALAPPDATA": directory,
                "PYTHONPATH": os.pathsep.join((directory, str(ROOT))),
            }
            environment.pop("PYTHONWARNINGS", None)
            return subprocess.run(
                [sys.executable, "-c", PROCESS], env=environment | filters,
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )

    def test_only_warnings_from_outside_pygobject_count_for_the_banner(self):
        result = self.run_process()
        self.assertEqual(0, result.returncode, result.stderr)
        library, total, log = json.loads(result.stdout)
        self.assertEqual((0, 1), (library, total))
        for origin in ("override", "event loop", "application call"):
            self.assertIn(f"{origin} is deprecated", log)

    def test_given_warning_filter_stays_in_force(self):
        result = self.run_process(PYTHONWARNINGS=GTK_SUITE_FILTER)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("DeprecationWarning: application call is deprecated", result.stderr)


if __name__ == "__main__":
    unittest.main()
