"""Validate the GUI process reported by an AppImage smoke probe."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _parent_pid(process: Path) -> int | None:
    try:
        for line in (process / "status").read_text().splitlines():
            if line.startswith("PPid:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _descends_from(pid: int, ancestor: int, proc: Path) -> bool:
    while pid > 1:
        if pid == ancestor:
            return True
        parent = _parent_pid(proc / str(pid))
        if parent is None or parent == pid:
            return False
        pid = parent
    return False


def find_application_child(wrapper_pid: int, appdir: Path, proc: Path = Path("/proc")) -> int:
    """Return exactly one real executable below the wrapper, otherwise fail closed."""
    expected_root = appdir.resolve()
    candidates: list[int] = []
    for process in proc.iterdir():
        if not process.name.isdecimal():
            continue
        try:
            pid = int(process.name)
            executable = (process / "exe").resolve(strict=True)
        except (OSError, ValueError):
            continue
        if pid == wrapper_pid or expected_root not in executable.parents:
            continue
        if _descends_from(pid, wrapper_pid, proc):
            candidates.append(pid)
    if len(candidates) != 1:
        raise RuntimeError("Could not identify exactly one actual AppImage child process")
    return candidates[0]


def resolve_reported_gui_pid(wrapper_pid: int, ready_log: Path, proc: Path = Path("/proc")) -> int:
    """Return the sole live GUI_READY PID when it belongs to the Xvfb process tree.

    The probe reports the GUI PID itself.  In the normal ``exec`` case it is the
    Xvfb wrapper PID; otherwise it must remain a descendant of that wrapper.
    Do not use executable location as identity: launchers may legitimately exec
    an interpreter or another executable outside the extracted AppImage.
    """
    try:
        lines = ready_log.read_text().splitlines()
    except OSError as error:
        raise RuntimeError("Could not read GUI readiness log") from error

    marker_lines = [line for line in lines if line == "GUI_READY" or line.startswith("GUI_READY ")]
    if len(marker_lines) != 1:
        raise RuntimeError("Expected exactly one GUI_READY marker")

    marker = marker_lines[0].split()
    if (
        len(marker) != 2
        or marker[0] != "GUI_READY"
        or not marker[1].isascii()
        or not marker[1].isdecimal()
    ):
        raise RuntimeError("GUI_READY marker has an invalid PID")
    pid = int(marker[1])
    if pid <= 0:
        raise RuntimeError("GUI_READY marker has an invalid PID")
    if not (proc / str(pid)).is_dir():
        raise RuntimeError("GUI_READY PID is not alive")
    if proc == Path("/proc"):
        try:
            os.kill(pid, 0)
        except OSError as error:
            raise RuntimeError("GUI_READY PID is not alive") from error
    if pid != wrapper_pid and not _descends_from(pid, wrapper_pid, proc):
        raise RuntimeError("GUI_READY PID is not below the Xvfb wrapper")
    return pid


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: appimage_process.py WRAPPER_PID READY_LOG")
    print(resolve_reported_gui_pid(int(sys.argv[1]), Path(sys.argv[2])))
