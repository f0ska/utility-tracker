"""The menu entry of an AppImage: its command as a desktop starts it, its icon and what it replaces."""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

if sys.platform != "linux":
    raise unittest.SkipTest("Only Linux has these menu entries")

from adapters.linux_menu import LinuxMenuEntry, appimage_menu_entry
from paths import APP_ID, installed_linux_icon_path, light_icon_path


class LinuxMenuTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / "мої дані \\ $x"
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root / "home"), "XDG_DATA_HOME": str(self.data),
        }))
        self.path = self.data / "applications" / f"{APP_ID}.desktop"

    def program(self, name: str, seen: Path) -> Path:
        path = self.root / name
        path.write_text(f"#!/bin/sh\nprintf '%s\\0' \"$0\" \"$@\" > '{seen}.part'\nmv '{seen}.part' '{seen}'\n")
        path.chmod(0o755)
        return path

    def test_desktop_starts_the_same_file_with_the_same_arguments(self):
        gio, validator = shutil.which("gio"), shutil.which("desktop-file-validate")
        if gio is None:
            self.skipTest("GIO starts the entry")
        for number, (name, option) in enumerate((
            ("UtilityTracker.AppImage", ()),
            ("UtilityTracker.AppImage", ("--appimage-extract-and-run",)),
            ("Мої \"програми\" 'x' `id` $HOME \\n\\ a=b %.AppImage", ()),
            ("100% %i %%.AppImage", ("--appimage-extract-and-run",)),
            ("Мої \"програми\" 'x' `id` $HOME \\n\\ a=b.AppImage", ("--appimage-extract-and-run",)),
            ("рядок\nтаб\t.AppImage", ()),
        )):
            with self.subTest(name=name, option=option):
                seen = self.root / f"seen{number}"
                command = [str(self.program(name, seen)), *option]
                entry = LinuxMenuEntry(command)
                self.assertFalse(entry.is_current())
                entry.add()
                self.assertTrue(entry.is_current())
                if validator is not None:
                    checked = subprocess.run([validator, str(self.path)], capture_output=True, text=True, timeout=15)
                    self.assertEqual((0, ""), (checked.returncode, checked.stdout + checked.stderr))
                started = subprocess.run([gio, "launch", str(self.path)], capture_output=True, text=True, timeout=15)
                self.assertEqual(0, started.returncode, started.stderr)
                deadline = monotonic() + 10
                while not seen.exists() and monotonic() < deadline:
                    sleep(0.01)
                self.assertEqual(command, seen.read_text().split("\0")[:-1])

    def test_entry_replaces_an_older_one_and_keeps_the_icon_of_the_user(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[Desktop Entry]\nName=Комуналка\nExec=python3 \"/old/app_qt.py\" %i\n")
        entry = LinuxMenuEntry(["/programs/UtilityTracker.AppImage"])
        self.assertFalse(entry.is_current())
        entry.add()
        icon = installed_linux_icon_path()
        self.assertEqual(light_icon_path().read_bytes(), icon.read_bytes())
        lines = self.path.read_text().splitlines()
        self.assertIn('Exec="/programs/UtilityTracker.AppImage"', lines)
        self.assertIn("Name=Комуналка", lines)
        # GIO reads the escaped path of the icon back.
        self.assertIn("Icon=" + str(icon).replace("\\", "\\\\").replace(" ", "\\s"), lines)
        icon.write_bytes(b"dark")
        LinuxMenuEntry(["/moved/UtilityTracker.AppImage"]).add()
        self.assertEqual(b"dark", icon.read_bytes())
        self.assertFalse(entry.is_current())
        self.assertEqual([self.path], list(self.path.parent.iterdir()))

    def test_hidden_entry_is_not_in_the_menu(self):
        entry = LinuxMenuEntry(["/programs/UtilityTracker.AppImage"])
        for line in ("NoDisplay=true", "Hidden=true", "NoDisplay = true"):
            with self.subTest(line=line):
                entry.add()
                self.assertTrue(entry.is_current())
                self.path.write_text(f"{self.path.read_text()}{line}\n")
                self.assertFalse(entry.is_current())
        entry.add()
        self.path.write_text(f"{self.path.read_text()}NoDisplay=false\n")
        self.assertTrue(entry.is_current())

    def test_failed_write_keeps_the_older_entry(self):
        LinuxMenuEntry(["/old.AppImage"]).add()
        before = self.path.read_bytes()
        with patch("adapters.linux_menu.os.replace", side_effect=OSError("No space left")):
            with self.assertRaises(OSError):
                LinuxMenuEntry(["/new.AppImage"]).add()
        with self.assertRaises(OSError):
            LinuxMenuEntry([os.fsdecode(b"/new\xff.AppImage")]).add()
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual([self.path], list(self.path.parent.iterdir()))

    def test_only_a_running_appimage_has_an_entry_which_repeats_its_start(self):
        self.assertIsNone(appimage_menu_entry())
        directory = self.root / "mount"
        directory.mkdir()
        image = self.root / "UtilityTracker.AppImage"
        for mounted, command in ((True, [str(image)]), (False, [str(image), "--appimage-extract-and-run"])):
            with (
                self.subTest(mounted=mounted), patch("sys.frozen", True, create=True),
                patch("sys.executable", str(directory / "UtilityTracker")),
                patch.dict(os.environ, {"APPIMAGE": str(image), "APPDIR": str(directory)}),
                patch("adapters.updates.appimage.os.path.ismount", return_value=mounted),
            ):
                entry = appimage_menu_entry()
                assert entry is not None
                self.assertFalse(entry.is_current())
                entry.add()
                self.assertTrue(LinuxMenuEntry(command).is_current())


if __name__ == "__main__":
    unittest.main()
