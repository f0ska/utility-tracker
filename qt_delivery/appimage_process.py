"""Find the real extracted AppImage application process below an Xvfb wrapper."""
from __future__ import annotations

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


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: appimage_process.py WRAPPER_PID APPDIR")
    print(find_application_child(int(sys.argv[1]), Path(sys.argv[2])))
