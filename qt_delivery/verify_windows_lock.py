"""Native delivery gate for the packaged Windows writer lock."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from .windows_probe import PackagedProbe, ProbeError, run_lock_probe


def _verify_timezone(executable: Path, environment: dict[str, str]) -> None:
    with PackagedProbe(executable, environment, "--timezone-probe") as probe:
        probe.require_success()
        if probe.result() != "TIMEZONE_READY\n":
            raise probe.failure("did not report its time zone")


def _verify_contention(executable: Path, environment: dict[str, str]) -> None:
    with PackagedProbe(executable, environment, "--lock-probe", "0") as contender:
        if contender.wait_exit() == 0 or "already open" not in (contender.result() or ""):
            raise contender.failure("a second process did not report contention")


def main() -> None:
    executable = Path(os.environ["UTILITYTRACKER_PACKAGED_EXE"]).resolve()
    with tempfile.TemporaryDirectory() as root:
        environment = os.environ | {
            "APPDATA": str(Path(root) / "roaming"), "LOCALAPPDATA": str(Path(root) / "local"),
        }
        _verify_timezone(executable, environment)
        # The holder outlives every wait of the contender and is ended by force.
        with PackagedProbe(executable, environment, "--lock-probe", "300") as holder:
            database = holder.wait_database()
            _verify_contention(executable, environment)
        # The first start follows the forced end, the second and the third a normal one.
        for seconds in (0, 0.1, 0):
            if run_lock_probe(executable, environment, seconds) != database:
                raise ProbeError("the packaged executable opened another database")


if __name__ == "__main__":
    main()
