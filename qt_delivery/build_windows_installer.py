"""Make the Windows installer and the update package from the built program directory."""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from adapters.updates.windows import FEED_NAME, PACKAGE_ID, package_name
from application.updates import Version, parse_version
from paths import VERSION_NAME
from qt_packaging import distribution_files

from .package_common import NAME

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_NAME = f"{NAME}-Setup.exe"
# Names the shortcuts and the entry in the installed programs, like the entry of the Linux menu.
TITLE = "Комуналка"
# Velopack needs a version also for a build that has none.
NO_VERSION = Version(0, 0, 1)


def _version_file(program: Path) -> Path:
    return program / "_internal" / VERSION_NAME


def program_version(program: Path) -> Version | None:
    """Return the version the program itself reports; None for a build without one."""
    path = _version_file(program)
    if not path.is_file():
        return None
    version = parse_version(path.read_text(encoding="utf-8").strip())
    if version is None:
        raise RuntimeError(f"The program has an invalid {VERSION_NAME}")
    return version


def newer_version(program: Path) -> Version:
    version = program_version(program) or NO_VERSION
    return version._replace(patch=version.patch + 1)


def pack(program: Path, version: Version, output: Path) -> None:
    vpk = shutil.which("vpk")
    if vpk is None:
        raise RuntimeError("vpk is not on PATH; qt_delivery/tool-pins.env names its version")
    subprocess.run([
        vpk, "--yes", "--skip-updates", "--legacyConsole", "pack",
        "--packId", PACKAGE_ID, "--packVersion", str(version), "--packTitle", TITLE, "--packAuthors", "f0ska",
        "--packDir", str(program), "--mainExe", f"{NAME}.exe", "--icon", str(distribution_files(ROOT).windows_icon),
        "--runtime", "win-x64", "--shortcuts", "Desktop,StartMenuRoot", "--delta", "None", "--noPortable",
        "--outputDir", str(output),
    ], check=True)


def build_installer(dist: Path) -> None:
    """Add the installer files of the release to the directory that has the program."""
    program = dist / NAME
    version = program_version(program) or NO_VERSION
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory)
        pack(program, version, output)
        for made, name in (
            (f"{PACKAGE_ID}-win-Setup.exe", INSTALLER_NAME), (package_name(version), package_name(version)),
            (FEED_NAME, FEED_NAME),
        ):
            shutil.copy2(output / made, dist / name)


def build_newer_package(dist: Path, output: Path) -> None:
    """Make an update for the installer check: the same program with a higher version."""
    version = newer_version(dist / NAME)
    with tempfile.TemporaryDirectory() as directory:
        program = Path(directory) / NAME
        shutil.copytree(dist / NAME, program)
        _version_file(program).write_text(f"{version}\n", encoding="utf-8", newline="\n")
        pack(program, version, output)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m qt_delivery.build_windows_installer", description=__doc__)
    parser.add_argument(
        "--newer", type=Path, metavar="DIRECTORY", help="make only an update with a higher version there, for the check",
    )
    arguments = parser.parse_args()
    if arguments.newer is None:
        build_installer(ROOT / "dist")
    else:
        build_newer_package(ROOT / "dist", arguments.newer)


if __name__ == "__main__":
    main()
