"""Bundle the Qt xcb plugin's non-glibc ELF closure into its Qt lib directory."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


# Keep this in sync with verify_appimage_xcb.sh: only these Ubuntu 22.04
# glibc runtime sonames, including the x86-64 loader, may resolve on host.
SYSTEM_LIBRARIES = re.compile(
    r"^(?:libc\.so\.6|libm\.so\.6|libdl\.so\.2|libpthread\.so\.0|librt\.so\.1|libresolv\.so\.2|libutil\.so\.1|ld-linux-x86-64\.so\.2)$"
)
LDD_MAPPED = re.compile(r"^\s*(\S+)\s+=>\s+(/\S*)\s+\([^)]*\)\s*$")
LDD_DIRECT = re.compile(r"^\s*(/\S*)\s+\([^)]*\)\s*$")
LDD_NOT_FOUND = re.compile(r"^\s*\S+\s+=>\s+not found\s*$")
LDD_VIRTUAL = re.compile(r"^\s*(?:linux-vdso|linux-gate)\.so(?:\.[0-9]+)*\s+\([^)]*\)\s*$")
RUNPATH = re.compile(r"\(RUNPATH\).*\[([^]]*)\]")
QXCB_NAME = "libqxcb.so"
QTGUI = re.compile(r"libQt[0-9]+Gui\.so(?:\..+)?$")


@dataclass(frozen=True)
class LddDependency:
    requested_name: str
    resolved_path: Path


def parse_ldd_output(output: str, binary_name: str) -> list[LddDependency]:
    resolved: list[LddDependency] = []
    content = [line for line in output.splitlines() if line.strip()]
    if len(content) == 1 and content[0].strip() == "statically linked":
        return resolved
    if any(line.strip() == "statically linked" for line in content):
        raise RuntimeError(f"unparseable ELF dependency while bundling {binary_name}")
    saw_content = False
    for line in content:
        saw_content = True
        if LDD_VIRTUAL.fullmatch(line):
            continue
        if LDD_NOT_FOUND.fullmatch(line):
            raise RuntimeError(f"unresolved ELF dependency while bundling {binary_name}")
        if match := LDD_MAPPED.fullmatch(line):
            requested_name, resolved_path = match.group(1), Path(match.group(2))
            if not is_safe_dependency_basename(requested_name):
                raise RuntimeError(f"unparseable ELF dependency while bundling {binary_name}")
            resolved.append(LddDependency(requested_name, resolved_path))
            continue
        if match := LDD_DIRECT.fullmatch(line):
            resolved_path = Path(match.group(1))
            resolved.append(LddDependency(resolved_path.name, resolved_path))
            continue
        raise RuntimeError(f"unparseable ELF dependency while bundling {binary_name}")
    if not saw_content:
        raise RuntimeError(f"unparseable ELF dependency while bundling {binary_name}")
    return resolved


def dependencies(binary: Path) -> list[LddDependency]:
    output = subprocess.check_output(["ldd", str(binary)], text=True, env={**os.environ, "LC_ALL": "C"})
    dependencies = parse_ldd_output(output, binary.name)
    canonicalized: list[LddDependency] = []
    for dependency in dependencies:
        try:
            resolved_path = dependency.resolved_path.resolve(strict=True)
        except FileNotFoundError as error:
            raise RuntimeError(f"unresolved ELF dependency while bundling {binary.name}") from error
        if is_system_library(dependency.requested_name) != is_system_library(resolved_path.name):
            raise RuntimeError(f"unparseable ELF dependency while bundling {binary.name}")
        canonicalized.append(LddDependency(dependency.requested_name, resolved_path))
    return canonicalized


def is_system_library(name: str) -> bool:
    return SYSTEM_LIBRARIES.fullmatch(name) is not None


def is_safe_dependency_basename(name: str) -> bool:
    """Return whether an ldd requested name is safe to use below Qt/lib."""
    return bool(name) and name not in {".", ".."} and "/" not in name and "\\" not in name


def _single(paths: Iterable[Path], description: str) -> Path:
    found = list(paths)
    if len(found) != 1:
        raise RuntimeError(f"expected exactly one {description}, found {len(found)}")
    return found[0]


def qt_topology(root: Path) -> tuple[Path, Path, Path]:
    """Return the xcb plugin, its matching QtGui binary, and Qt's lib directory."""
    plugin = _single(root.rglob(QXCB_NAME), "Qt xcb platform plugin")
    if plugin.parent.name != "platforms" or plugin.parent.parent.name != "plugins":
        raise RuntimeError("Qt xcb plugin is not in Qt/plugins/platforms")
    qt_root = plugin.parent.parent.parent
    if qt_root.name != "Qt":
        raise RuntimeError("Qt xcb plugin is not rooted at a Qt directory")
    qt_lib = qt_root / "lib"
    if not qt_lib.is_dir():
        raise RuntimeError("Qt xcb plugin has no sibling Qt/lib directory")
    canonical_qt_lib = qt_lib.resolve(strict=True)
    qtgui = _single((path for path in qt_lib.iterdir() if QTGUI.fullmatch(path.name)), "QtGui library in Qt/lib")
    try:
        canonical_qtgui = qtgui.resolve(strict=True)
    except OSError as error:
        raise RuntimeError("QtGui library in Qt/lib cannot be resolved") from error
    if not canonical_qtgui.is_file() or not canonical_qtgui.is_relative_to(canonical_qt_lib):
        raise RuntimeError("QtGui library is not a regular file inside Qt/lib")
    return plugin, canonical_qtgui, canonical_qt_lib


def runpath_entries(dynamic_section: str) -> list[str]:
    match = RUNPATH.search(dynamic_section)
    if not match:
        raise RuntimeError("ELF binary has no DT_RUNPATH")
    entries = match.group(1).split(":")
    if not entries or any(
        not entry
        or (entry != "$ORIGIN" and not entry.startswith("$ORIGIN/"))
        or (entry.startswith("$ORIGIN/") and any(part in ("", ".") for part in entry[8:].split("/")))
        for entry in entries
    ):
        raise RuntimeError("ELF binary has unsafe DT_RUNPATH")
    return entries


def validate_qxcb_runpath(plugin: Path) -> None:
    entries = runpath_entries(subprocess.check_output(["readelf", "-d", str(plugin)], text=True))
    if "$ORIGIN/../../lib" not in entries:
        raise RuntimeError("Qt xcb plugin DT_RUNPATH lacks $ORIGIN/../../lib")
    if plugin.parent.name != "platforms" or plugin.parent.parent.name != "plugins":
        raise RuntimeError("Qt xcb plugin is not in Qt/plugins/platforms")
    qt_root = plugin.parent.parent.parent
    if qt_root.name != "Qt":
        raise RuntimeError("Qt xcb plugin is not rooted at a Qt directory")
    root_parts = qt_root.parts
    canonical_qt_root = qt_root.resolve(strict=True)
    for entry in entries:
        candidate_parts = list(plugin.parent.parts)
        if entry != "$ORIGIN":
            suffix = entry.removeprefix("$ORIGIN/")
            for part in suffix.split("/"):
                if part in ("", "."):
                    continue
                if part == "..":
                    if len(candidate_parts) <= len(root_parts):
                        raise RuntimeError("ELF binary has unsafe DT_RUNPATH")
                    candidate_parts.pop()
                else:
                    candidate_parts.append(part)
        if tuple(candidate_parts[:len(root_parts)]) != root_parts:
            raise RuntimeError("ELF binary has unsafe DT_RUNPATH")
        candidate = Path(*candidate_parts)
        try:
            canonical_candidate = candidate.resolve(strict=True)
        except FileNotFoundError as error:
            raise RuntimeError("ELF binary has unsafe DT_RUNPATH") from error
        if not canonical_candidate.is_relative_to(canonical_qt_root):
            raise RuntimeError("ELF binary has unsafe DT_RUNPATH")


def set_origin_runpath(binary: Path) -> None:
    """Set the exact, local-only runpath required for closure members."""
    subprocess.run(["patchelf", "--set-rpath", "$ORIGIN", str(binary)], check=True)
    dynamic_section = subprocess.check_output(["readelf", "-d", str(binary)], text=True)
    match = RUNPATH.search(dynamic_section)
    if not match or match.group(1) != "$ORIGIN":
        raise RuntimeError(f"failed to set exact $ORIGIN DT_RUNPATH on {binary.name}")


def main(root: Path | None = None) -> None:
    root = root or Path(__file__).resolve().parents[1] / "AppDir"
    plugin, qtgui, destination = qt_topology(root)
    validate_qxcb_runpath(plugin)  # qxcb is supplied by Qt; never rewrite it.
    queue = [qtgui, plugin]  # QtGui must be locally resolvable before qxcb's ldd walk.
    seen: set[Path] = set()
    while queue:
        binary = queue.pop(0)
        if binary in seen:
            continue
        seen.add(binary)
        if binary != plugin:
            set_origin_runpath(binary)
        for library in dependencies(binary):
            if is_system_library(library.requested_name):
                continue
            bundled = destination / library.requested_name
            if not bundled.exists():
                shutil.copy2(library.resolved_path, bundled)
            queue.append(bundled)


if __name__ == "__main__":
    main()
