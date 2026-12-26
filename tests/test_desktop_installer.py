import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "install_desktop_entry.sh"
APP_ID = "io.github.f0ska.utilitytracker"


class DesktopInstallerTests(unittest.TestCase):
    def _run(self, *arguments, data_root: str = "", scheme: str | None = None):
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
        if scheme is not None:
            utility = commands / "gdbus"
            utility.write_text(
                "#!/usr/bin/env bash\n"
                '[[ "$*" == *"org.freedesktop.portal.Settings.Read org.freedesktop.appearance color-scheme" ]] || exit 1\n'
                + (f"printf '%s\\n' {shlex.quote(scheme)}\n" if scheme else "exit 1\n"),
            )
            utility.chmod(0o755)
        environment = os.environ | {
            "HOME": str(home),
            "XDG_DATA_HOME": str(home / data_root) if data_root else "",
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
        self.assertEqual((ROOT / "assets/icon-light.svg").read_bytes(), icon.read_bytes())
        entry = entry_path.read_bytes()
        self.assertEqual(entry, shortcut_path.read_bytes())
        executable = ROOT / ("app_qt.py" if mode == "qt" else "app_gtk.py")
        self.assertEqual(
            {
                "Type": "Application",
                "Name": "Комуналка",
                "Comment": "Track utility readings, bills, payments, and tariffs",
                "Exec": f'python3 "{executable}" %i',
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
        for arguments in (
            ("invalid",), ("qt", "extra"), ("qt", "gtk"), ("--icon",),
            ("--icon", "unknown"), ("--icon", "dark", "--icon", "light"),
        ):
            with self.subTest(arguments=arguments):
                result, home = self._run(*arguments)
                self.assertEqual(2, result.returncode)
                self.assertIn("Usage:", result.stderr)
                self.assertFalse((home / ".local").exists())


    def test_selects_and_installs_the_requested_artwork(self):
        for arguments, scheme, expected in (
            (("--icon", "dark", "qt"), "(<uint32 2>,)", "dark"),
            (("gtk", "--icon", "light"), "(<uint32 1>,)", "light"),
            (("--icon", "auto"), "(<uint32 1>,)", "dark"),
            (("--icon", "auto"), "(<<uint32 1>>,)", "dark"),
            (("--icon", "auto"), "(<uint32 2>,)", "light"),
            (("--icon", "auto"), "(<uint32 0>,)", "light"),
            (("--icon", "auto"), "(<uint32 8>,)", "light"),
            (("--icon", "auto"), "", "light"),
        ):
            with self.subTest(arguments=arguments, scheme=scheme):
                result, home = self._run(*arguments, data_root="install", scheme=scheme)
                self.assertEqual(0, result.returncode, result.stderr)
                data = home / "install"
                icon = data / "icons/hicolor/scalable/apps" / f"{APP_ID}.svg"
                menu = data / "applications" / f"{APP_ID}.desktop"
                shortcut = home / "Desktop" / menu.name
                self.assertEqual(menu.read_bytes(), shortcut.read_bytes())
                self.assertEqual(str(icon), self._desktop_fields(menu.read_text())["Icon"])
                self.assertEqual((ROOT / f"assets/icon-{expected}.svg").read_bytes(), icon.read_bytes())

    def _launch(
        self, home: Path, desktop_file: Path | None = None,
        *, mode: str = "qt", probe_file: Path = Path(__file__).resolve(),
    ) -> str:
        launch_root = home / "launch"
        observation = home / "observed"
        environment = os.environ | {
            "HOME": str(home),
            "XDG_DATA_HOME": str(launch_root),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_STATE_HOME": str(home / "state"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "QT_QPA_PLATFORM": "offscreen",
            "ICON_OBSERVATION": str(observation),
            "PYTHONPATH": str(ROOT),
        }
        if mode == "gtk":
            environment["GDK_BACKEND"] = "x11"
        else:
            environment["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={home / 'test-session-bus'}"
        observation.unlink(missing_ok=True)
        probe = [sys.executable, str(probe_file), str(ROOT / f"app_{mode}.py")]
        if desktop_file is None:
            result = subprocess.run(probe, env=environment, cwd=ROOT, capture_output=True, timeout=15)
            self.assertEqual(0, result.returncode, result.stderr.decode())
        else:
            commands = home / "launch-commands"
            commands.mkdir(exist_ok=True)
            shim = commands / "python3"
            launch_status = home / "launch-status"
            launch_status.unlink(missing_ok=True)
            temporary_status = shlex.quote(str(launch_status.with_suffix(".tmp")))
            status_path = shlex.quote(str(launch_status))
            shim.write_text(
                "#!/usr/bin/env bash\n"
                f'{shlex.join(probe[:2])} "$@"\n'
                "status=$?\n"
                f'printf "%s\\n" "$status" > {temporary_status}\n'
                f'mv -- {temporary_status} {status_path}\n'
                'exit "$status"\n'
            )
            shim.chmod(0o755)
            environment["PATH"] = f"{commands}:{os.environ['PATH']}"
            gio = shutil.which("gio")
            self.assertIsNotNone(gio, "GIO launcher must be installed")
            assert gio is not None
            result = subprocess.run([gio, "launch", str(desktop_file)], cwd=ROOT, env=environment, capture_output=True, timeout=15)
            self.assertEqual(0, result.returncode, result.stderr.decode())
            deadline = time.monotonic() + 10
            while not launch_status.is_file() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(launch_status.is_file(), f"source {mode} did not exit after launch")
            self.assertEqual("0", launch_status.read_text().strip(), result.stderr.decode())
        self.assertTrue(observation.is_file(), f"source {mode} did not publish a rendered icon")
        return observation.read_text()

    def test_qt_launch_renders_install_root_icon_with_different_launch_root(self):
        result, home = self._run("qt", "--icon", "dark", data_root=r"install root\icons")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("dark", self._launch(home, home / "Desktop" / f"{APP_ID}.desktop"))

    def test_qt_direct_start_resolves_and_preserves_installed_artwork(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            installed = home / "launch/icons/hicolor/scalable/apps" / f"{APP_ID}.svg"
            installed.parent.mkdir(parents=True)
            legacy = (ROOT / "icon.svg").read_bytes()
            custom = b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#ff00ff"/></svg>'
            (home / "custom.svg").write_bytes(custom)
            for name, artwork in (
                ("light", None),
                ("light", legacy),
                ("light", b"not an image"),
                ("dark", (ROOT / "assets/icon-dark.svg").read_bytes()),
                ("custom", custom),
            ):
                with self.subTest(artwork=artwork):
                    if artwork is not None:
                        installed.write_bytes(artwork)
                    self.assertEqual(name, self._launch(home))
                    if artwork is None:
                        self.assertFalse(installed.exists())
                    else:
                        self.assertEqual(artwork, installed.read_bytes())


if __name__ == "__main__":
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon

    import app_qt
    import db
    from composition import qt_application

    create_application = qt_application.create_qt_application

    def observe_application(argv, theme):
        application = create_application(argv, theme)

        def observe():
            try:
                actual = application.windowIcon().pixmap(64, 64).toImage()
                observed = "unknown"
                for name, path in {
                    "light": ROOT / "assets/icon-light.svg",
                    "dark": ROOT / "assets/icon-dark.svg",
                    "legacy": ROOT / "icon.svg",
                    "custom": Path.home() / "custom.svg",
                }.items():
                    if actual == QIcon(str(path)).pixmap(64, 64).toImage():
                        observed = name
                        break
                output = Path(os.environ["ICON_OBSERVATION"])
                temporary = output.with_suffix(".tmp")
                temporary.write_text(observed)
                temporary.replace(output)
            finally:
                # A test that timed out has removed the directory of the observation.
                application.quit()

        QTimer.singleShot(0, observe)
        return application

    with tempfile.TemporaryDirectory(prefix="utilitytracker-icon-") as directory:
        database = Path(directory) / "fixture.db"
        db.init_db(database, desktop=True)
        with (
            patch.object(app_qt, "working_database_path", return_value=Path(database)),
            patch.object(qt_application, "create_qt_application", observe_application),
            # Nobody can close the window that explains a failed start.
            patch.object(app_qt.QMessageBox, "critical"),
        ):
            raise SystemExit(app_qt.main(sys.argv[2:]))
