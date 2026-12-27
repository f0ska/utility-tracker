"""Start the probes of the packaged Windows program and read their results.

The program is windowed, so its standard streams may not exist. Only the result file and
the exit status decide.
"""
from __future__ import annotations

import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType

TIMEOUT = 60.0


class ProbeError(RuntimeError):
    pass


def parse_lock_ready(result: str) -> Path:
    lines = result.splitlines()
    if len(lines) != 1 or not lines[0].startswith("LOCK_READY "):
        raise ProbeError(f"packaged executable did not report one storage path: {result!r}")
    reported = lines[0].removeprefix("LOCK_READY ")
    if not reported:
        raise ProbeError("packaged executable reported an empty storage path")
    return Path(reported)


class PackagedProbe:
    """One start of the program with a result file of its own; leaving the context stops it."""

    def __init__(self, executable: Path, environment: Mapping[str, str], *arguments: str):
        self._description = " ".join(arguments)
        self._directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._result = Path(self._directory.name) / "result.txt"
        self._process = subprocess.Popen(
            [str(executable), *arguments, "--probe-result", str(self._result)],
            cwd=tempfile.gettempdir(), env=dict(environment),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def __enter__(self) -> PackagedProbe:
        return self

    def __exit__(
        self, _type: type[BaseException] | None, _error: BaseException | None, _traceback: TracebackType | None,
    ) -> None:
        self.terminate()
        self._directory.cleanup()

    def result(self) -> str | None:
        """Return the text of the result file, or None while it cannot be read yet."""
        try:
            return self._result.read_text(encoding="utf-8")
        except (FileNotFoundError, PermissionError):
            # Windows can refuse to open a file while it gets its final name.
            return None

    def failure(self, problem: str) -> ProbeError:
        try:
            found = f"its result file has: {self._result.read_text(encoding='utf-8').strip()}"
        except FileNotFoundError:
            found = "it wrote no result file"
        except PermissionError as error:
            found = f"its result file could not be read: {error}"
        return ProbeError(
            f"{self._description}: {problem} (exit status {self._process.poll()}); {found}"
        )

    def wait_database(self) -> Path:
        """Return the database once the program reports that it holds the lock."""
        deadline = time.monotonic() + TIMEOUT
        while True:
            # Ask for the exit first: the file is complete once the process has ended.
            ended = self._process.poll() is not None
            text = self.result()
            if text is not None:
                try:
                    database = parse_lock_ready(text)
                except ProbeError as error:
                    raise self.failure(str(error)) from error
                if not database.is_file():
                    raise self.failure("the reported database does not exist")
                return database
            if ended:
                raise self.failure("ended without reporting its lock")
            if time.monotonic() >= deadline:
                raise self.failure("did not report its lock in time")
            time.sleep(0.05)

    def wait_exit(self) -> int:
        try:
            return self._process.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise self.failure("did not end in time") from error

    def has_ended(self) -> bool:
        return self._process.poll() is not None

    def require_success(self) -> None:
        if self.wait_exit() != 0:
            raise self.failure("failed")

    def terminate(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
            self._process.wait(timeout=TIMEOUT)


def run_lock_probe(executable: Path, environment: Mapping[str, str], seconds: float = 0) -> Path:
    """Lock and release the working database once and return its path."""
    with PackagedProbe(executable, environment, "--lock-probe", str(seconds)) as probe:
        database = probe.wait_database()
        probe.require_success()
        return database
