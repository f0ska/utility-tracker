"""Verify ZIP re-extraction retains only the external packaged data root."""
from __future__ import annotations

import os
import subprocess
import tempfile
import zipfile
from pathlib import Path


def _run(executable: Path, environment: dict[str, str]) -> str:
    completed = subprocess.run(
        [str(executable), "--lock-probe", "0"], cwd=Path(tempfile.gettempdir()), env=environment,
        text=True, capture_output=True, timeout=20, check=True,
    )
    ready = next((line for line in completed.stdout.splitlines() if line.startswith("LOCK_READY ")), None)
    if ready is None:
        raise RuntimeError("packaged executable did not report a storage path")
    return ready.removeprefix("LOCK_READY ")


def main() -> None:
    archive = Path(os.environ["UTILITYTRACKER_PORTABLE_ZIP"]).resolve()
    with tempfile.TemporaryDirectory() as root:
        root = Path(root)
        first, replacement = root / "first", root / "replacement"
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(first)
            bundle.extractall(replacement)
        executable_name = "UtilityTracker.exe"
        exe_a = next(first.rglob(executable_name))
        exe_b = next(replacement.rglob(executable_name))
        environment = os.environ | {"LOCALAPPDATA": str(root / "external-data")}
        path_a, path_b = _run(exe_a, environment), _run(exe_b, environment)
        expected = root / "external-data" / "utilitytracker-qt" / "utility_tracker.db"
        if Path(path_a) != expected or Path(path_b) != expected or not expected.is_file():
            raise RuntimeError("portable replacement did not reuse the sole external packaged database")
        for artifact in (first, replacement):
            if any(artifact.rglob("utility_tracker.db")):
                raise RuntimeError("portable artifact tree contains an application database")


if __name__ == "__main__":
    main()
