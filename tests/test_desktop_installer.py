import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "install_desktop_entry.sh"
APP_ID = "io.github.f0ska.utilitytracker"


class DesktopInstallerTests(unittest.TestCase):
    def _run(self, *arguments):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name) / "home"
        desktop = home / "Desktop"
        desktop.mkdir(parents=True)
        commands = Path(temporary.name) / "commands"
        commands.mkdir()
        (commands / "xdg-user-dir").write_text(
            "#!/usr/bin/env bash\nprintf '%s\\n' \"$HOME/Desktop\"\n",
            encoding="utf-8",
        )
        (commands / "xdg-user-dir").chmod(0o755)
        for command in ("gio", "gtk-update-icon-cache", "update-desktop-database"):
            utility = commands / command
            utility.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            utility.chmod(0o755)
        environment = os.environ | {
            "HOME": str(home),
            "PATH": f"{commands}:{os.environ['PATH']}",
        }
        result = subprocess.run(
            ["bash", str(INSTALLER), *arguments],
            cwd=ROOT,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        return result, home

    def _desktop_fields(self, entry: str) -> dict[str, str]:
        lines = entry.splitlines()
        self.assertEqual("[Desktop Entry]", lines[0])
        fields = {}
        for line in lines[1:]:
            self.assertIn("=", line)
            key, value = line.split("=", 1)
            self.assertNotIn(key, fields, f"duplicate desktop key: {key}")
            fields[key] = value
        return fields

    def _assert_entry(self, home: Path, mode: str) -> None:
        applications = home / ".local/share/applications"
        icon = home / ".local/share/icons/hicolor/scalable/apps" / f"{APP_ID}.svg"
        entry_path = applications / f"{APP_ID}.desktop"
        shortcut_path = home / "Desktop" / f"{APP_ID}.desktop"
        entry = entry_path.read_bytes()
        self.assertEqual(entry, shortcut_path.read_bytes())
        executable = ROOT / ("app_qt.py" if mode == "qt" else "app_gtk.py")
        suffix = " --local-database" if mode == "qt" else ""
        self.assertEqual(
            {
                "Type": "Application",
                "Name": "Комуналка",
                "Comment": "Track utility readings, bills, payments, and tariffs",
                "Exec": f'python3 "{executable}"{suffix}',
                "Icon": str(icon),
                "Terminal": "false",
                "Categories": f"Utility;{'Qt' if mode == 'qt' else 'GTK'};",
                "StartupNotify": "true",
                "StartupWMClass": APP_ID,
            },
            self._desktop_fields(entry.decode()),
        )

    def test_default_and_explicit_gtk_install_the_gtk_entry(self):
        for arguments in ((), ("gtk",)):
            with self.subTest(arguments=arguments):
                result, home = self._run(*arguments)
                self.assertEqual(0, result.returncode, result.stderr)
                self._assert_entry(home, "gtk")

    def test_qt_installs_local_mode_entry(self):
        result, home = self._run("qt")
        self.assertEqual(0, result.returncode, result.stderr)
        self._assert_entry(home, "qt")

    def test_invalid_or_extra_arguments_fail_before_writes(self):
        for arguments in (("invalid",), ("qt", "extra")):
            with self.subTest(arguments=arguments):
                result, home = self._run(*arguments)
                self.assertEqual(2, result.returncode)
                self.assertIn("Usage:", result.stderr)
                self.assertFalse((home / ".local").exists())
