"""Assemble an AppDir from the Ubuntu 22.04-native PyInstaller layout."""
from __future__ import annotations

import shutil
import subprocess
import sys
import sysconfig
from datetime import UTC, datetime
from pathlib import Path

from qt_packaging import distribution_files

from .package_common import (
    NAME,
    build_program,
    copy_notices,
    copy_tracked_licenses,
    write_file_manifest,
)

ROOT = Path(__file__).resolve().parents[1]
# The tracked licence texts cover the libraries that come from here; all others are from Ubuntu.
TRACKED_ORIGINS = (Path(sysconfig.get_path("purelib")), Path(sys.base_prefix))
UBUNTU_SHARE = Path("/usr/share")
SYSTEM_INDEX = """# Libraries from Ubuntu

These libraries are copied from the Ubuntu packages below. `<package>/copyright` has the notices of a
package, and `common-licenses/` the licence texts they refer to. The last column links the source.

On {date} the build changed the run path of the libraries in `PySide6/Qt/lib`, those of Qt included.

Libraries under the LGPL "or any later version", such as those of glib2.0, util-linux, systemd, libgcrypt20,
libgpg-error and keyutils, are conveyed under LGPL-3.0; libstdc++ and libgcc under GPL-3.0 with the GCC
Runtime Library Exception. The chosen licence is AFL-2.1 for dbus, BSD-3-Clause for libcap and zstd,
and the FreeType License for freetype.

| Package | Version | Files | Source |
| --- | --- | --- | --- |
"""


def remove_optional_gtk3_platformtheme(layout: Path) -> None:
    """Exclude the unsupported GTK3 platform theme without touching XCB/XDG."""
    for plugin in layout.rglob("libqgtk3.so"):
        if plugin.parent.name == "platformthemes":
            plugin.unlink()
    if any(layout.rglob("libqgtk3.so")):
        raise RuntimeError("GTK3 platformtheme remained in the AppImage layout")
    if next(layout.rglob("libqxcb.so"), None) is None:
        raise RuntimeError("PyInstaller layout lacks the Qt xcb platform plugin")
    if next(layout.rglob("libqxdgdesktopportal.so"), None) is None:
        raise RuntimeError("PyInstaller layout lacks the Qt XDG platformtheme plugin")


def _ubuntu_package(name: str) -> str:
    """Return the installed Ubuntu package that owns a file of this name."""
    # By name: dpkg knows /lib/... for files that resolve to /usr/lib/... .
    found = subprocess.run(["dpkg-query", "--search", f"*/{name}"], capture_output=True, text=True, check=False)
    owners = {line.rpartition(": ")[0].partition(":")[0] for line in found.stdout.splitlines()}
    if len(owners) != 1:
        raise RuntimeError(f"Bundled library is not from exactly one known origin: {name} {sorted(owners)}")
    return owners.pop()


def copy_system_notices(program: Path, destination: Path) -> None:
    """Collect the notices of every library that the program directory has from Ubuntu."""
    tracked = {path.name for origin in TRACKED_ORIGINS for path in origin.rglob("*")}
    packages: dict[str, set[str]] = {}
    for path in program.rglob("*"):
        if path == program / NAME or path.name in tracked or not path.is_file():
            continue
        with path.open("rb") as file:
            if file.read(4) == b"\x7fELF":
                packages.setdefault(_ubuntu_package(path.name), set()).add(path.name)
    rows = []
    for package, files in sorted(packages.items()):
        notice = UBUNTU_SHARE / "doc" / package / "copyright"
        if not notice.is_file():
            raise RuntimeError(f"Ubuntu package has no copyright file: {package}")
        (destination / package).mkdir(parents=True)
        shutil.copy2(notice, destination / package / "copyright")
        version, source, source_version = subprocess.run(
            ["dpkg-query", "--show", "--showformat", "${Version} ${source:Package} ${source:Version}", package],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        names = ", ".join(f"`{name}`" for name in sorted(files))
        rows.append(
            f"| `{package}` | {version} | {names} | https://launchpad.net/ubuntu/+source/{source}/{source_version} |\n"
        )
    shutil.copytree(UBUNTU_SHARE / "common-licenses", destination / "common-licenses")
    index = SYSTEM_INDEX.format(date=datetime.now(UTC).date()) + "".join(rows)
    (destination / "PACKAGES.md").write_text(index, encoding="utf-8")


def main() -> None:
    appdir = ROOT / "AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    program = appdir / "usr" / "bin" / NAME
    shutil.copytree(build_program(ROOT), program)
    remove_optional_gtk3_platformtheme(program)
    subprocess.run([sys.executable, "-m", "qt_delivery.bundle_linux_dependencies"], cwd=ROOT, check=True)
    apprun = appdir / "AppRun"
    apprun.write_text("#!/bin/sh\nexec \"$APPDIR/usr/bin/UtilityTracker/UtilityTracker\" \"$@\"\n")
    apprun.chmod(0o755)
    shutil.copy2(distribution_files(ROOT).icon, appdir / "utilitytracker.svg")
    (appdir / "utilitytracker.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=UtilityTracker\nExec=UtilityTracker\nIcon=utilitytracker\nCategories=Office;\n"
    )
    notices = appdir / "usr" / "share" / "licenses" / NAME
    copy_notices(notices)
    for name in ("appimage-runtime", "cryptography", "cffi"):
        copy_tracked_licenses(name, notices)
    copy_system_notices(program, notices / "system")
    write_file_manifest(program, notices)


if __name__ == "__main__":
    main()
