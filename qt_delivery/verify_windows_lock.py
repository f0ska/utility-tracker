"""Native delivery gate for the packaged Windows writer lock."""
from __future__ import annotations

import os
import queue
import subprocess
import tempfile
import threading
import time
from pathlib import Path


def _start(executable: Path, environment: dict[str, str], seconds: float) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [str(executable), "--lock-probe", str(seconds)], cwd=Path(tempfile.gettempdir()),
        env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _verify_timezone(executable: Path, environment: dict[str, str]) -> None:
    result = subprocess.run(
        [str(executable), "--timezone-probe"], cwd=Path(tempfile.gettempdir()),
        env=environment, text=True, capture_output=True, timeout=20,
    )
    if result.returncode != 0:
        raise RuntimeError(f"packaged timezone probe failed: {result.stderr}")


def _wait_ready(process: subprocess.Popen[str], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    lines: queue.Queue[str] = queue.Queue()
    if process.stdout is None:
        raise RuntimeError("lock holder stdout is unavailable")
    threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
    while time.monotonic() < deadline:
        try:
            line = lines.get(timeout=min(0.1, deadline - time.monotonic()))
        except queue.Empty:
            line = ""
        if line.startswith("LOCK_READY "):
            return
        if process.poll() is not None:
            raise RuntimeError(f"lock holder exited early: {process.stderr.read() if process.stderr else ''}")
    raise RuntimeError("packaged executable did not acquire its writer lock in time")


def main() -> None:
    executable = Path(os.environ["UTILITYTRACKER_PACKAGED_EXE"]).resolve()
    with tempfile.TemporaryDirectory() as root:
        environment = os.environ | {
            "APPDATA": str(Path(root) / "roaming"), "LOCALAPPDATA": str(Path(root) / "local"),
        }
        _verify_timezone(executable, environment)
        holder = _start(executable, environment, 30)
        try:
            _wait_ready(holder)
            contender = _start(executable, environment, 0)
            _, stderr = contender.communicate(timeout=20)
            if contender.returncode == 0 or "already open" not in stderr:
                raise RuntimeError(f"second process did not report contention: {stderr}")
            holder.terminate()
            holder.wait(timeout=20)
            retry = _start(executable, environment, 0)
            _wait_ready(retry)
            if retry.wait(timeout=20) != 0:
                raise RuntimeError("lock was not released after forced termination")
            normal = _start(executable, environment, 0.1)
            _wait_ready(normal)
            if normal.wait(timeout=20) != 0:
                raise RuntimeError("lock holder did not exit normally")
            final = _start(executable, environment, 0)
            _wait_ready(final)
            if final.wait(timeout=20) != 0:
                raise RuntimeError("lock was not released after normal exit")
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait(timeout=20)


if __name__ == "__main__":
    main()
