import argparse
import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMessageBox

from adapters.settings import SettingsStore
from adapters.sqlite_backups import SQLiteBackups
from adapters.updates import describe_updates
from app_logging import APP_LOGGER_NAME, setup_logging
from application.backups import BackupError, OtherProcessError
from application.desktop.household_workflow import kyiv_clock
from application.updates import UpdateError, UpdateFailure, UpdateInstaller
from composition.launch import WorkspaceLaunch, run_desktop
from composition.qt_application import QtDesktop
from database_safety import publish_new_file
from db_location import working_database_path
from paths import is_packaged, light_icon_path, resolve_linux_icon
from presentation.command_errors import is_user_text, storage_error_message
from presentation.updates import update_not_applied_message
from qt_packaging import resource_path
from qt_ui.bootstrap import create_qt_application

LOGGER = logging.getLogger(APP_LOGGER_NAME)
# What the end of the process releases.
_held_until_exit: list[ExitStack] = []


def _uses_source_linux_icon() -> bool:
    return sys.platform == "linux" and not is_packaged()


def _application_icon(launcher_icon: str | None = None) -> QIcon:
    if not _uses_source_linux_icon():
        return QIcon(str(resource_path("assets/icon-light.svg")))
    selected = resolve_linux_icon(launcher_icon)
    icon = QIcon(str(selected))
    if selected != light_icon_path() and icon.pixmap(64, 64).isNull():
        return QIcon(str(light_icon_path()))
    return icon


def _restore_library_path() -> None:
    """Undo the library path of the bundle, which programs started from here must not load.

    The loader of this process has already read it.
    """
    if sys.platform != "linux" or not is_packaged():
        return
    original = os.environ.get("LD_LIBRARY_PATH_ORIG")
    if original is None:
        os.environ.pop("LD_LIBRARY_PATH", None)
    else:
        os.environ["LD_LIBRARY_PATH"] = original


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Start the UtilityTracker Qt desktop", allow_abbrev=False,
    )
    parser.add_argument(
        "--database",
        metavar="PATH",
        help="open an existing database apart from the working one, with its own backups",
    )
    # Desktop entries installed before the working database became the only one pass it.
    parser.add_argument("--local-database", action="store_true", help=argparse.SUPPRESS)
    # A restart names the database it leaves and the one it opens.
    parser.add_argument("--backup-handoff", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument(
        "--lock-probe",
        type=float,
        metavar="SECONDS",
        help="lock the database of an ordinary launch for SECONDS without a window and exit",
    )
    parser.add_argument(
        "--timezone-probe",
        action="store_true",
        help="resolve the Kyiv timezone from the packaged runtime and exit",
    )
    parser.add_argument(
        "--update-probe",
        action="store_true",
        help="report the version and whether this copy of the program can install a newer one, and exit",
    )
    parser.add_argument(
        "--gui-probe",
        type=float,
        metavar="SECONDS",
        help="start Qt, report event-loop readiness, and exit after SECONDS",
    )
    parser.add_argument(
        "--probe-result",
        type=Path,
        metavar="PATH",
        help="write the result of --lock-probe, --timezone-probe or --update-probe to this new file; "
        "a windowed build has no standard streams",
    )
    if _uses_source_linux_icon():
        parser.add_argument("--icon", metavar="PATH", help="use the desktop launcher's icon")
    return parser


def _report_probe(result: Path | None, text: str) -> None:
    """Publish the complete text at once, never over a file: another process waits for it."""
    if result is None:
        return
    partial_result = result.with_name(f"{result.name}.part")
    output = partial_result.open("x", encoding="utf-8")
    try:
        with output:
            output.write(f"{text}\n")
        publish_new_file(partial_result, result)
    finally:
        partial_result.unlink(missing_ok=True)


class _LockProbe:
    """Hold the database of a launch without a window, a recorded selection or backups."""

    def __init__(self, seconds: float, result: Path | None, launch: WorkspaceLaunch):
        self._seconds = seconds
        self._result = result
        self._launch = launch

    def run(self, argv: list[str], /) -> int:
        del argv
        if self._launch.issue is not None:
            raise BackupError(self._launch.issue)
        self._launch.open()
        ready = f"LOCK_READY {self._launch.database}"
        print(ready, flush=True)
        _report_probe(self._result, ready)
        time.sleep(self._seconds)
        return 0


def _hold_lock(arguments: list[str], seconds: float, result: Path | None) -> int:
    def restart(_arguments: list[str]) -> None:
        raise RuntimeError("The lock probe does not restart")

    return run_desktop(
        [sys.argv[0], *arguments], working_database_path, partial(_LockProbe, seconds, result),
        settings=SettingsStore(), restart=restart,
    )


def _probe_timezone(result: Path | None) -> int:
    kyiv_clock()
    _report_probe(result, "TIMEZONE_READY")
    return 0


def _probe_updates(result: Path | None) -> int:
    ready = f"UPDATE_READY {describe_updates()}"
    print(ready, flush=True)
    _report_probe(result, ready)
    return 0


def _run_probe(probe: Callable[[], int], result: Path | None, parser: argparse.ArgumentParser) -> int:
    """Report a failure here: a windowed build shows an unhandled one in a dialog and waits."""
    try:
        return probe()
    except Exception as error:
        LOGGER.exception("The probe failed")
        message = str(error) or repr(error)
        try:
            _report_probe(result, message)
        except OSError:
            LOGGER.exception("Could not write the probe result")
        parser.error(message)


def _probe_interface(seconds: float) -> int:
    application = create_qt_application([sys.argv[0]], SettingsStore().theme())

    def ready() -> None:
        print(f"GUI_READY {os.getpid()}", flush=True)
        QTimer.singleShot(round(seconds * 1000), application.quit)

    QTimer.singleShot(0, ready)
    return application.exec()


def main(arguments: list[str] | None = None) -> int:
    _restore_library_path()
    parser = build_parser()
    parsed = parser.parse_args(arguments)
    arguments = sys.argv[1:] if arguments is None else arguments
    if parsed.timezone_probe:
        return _run_probe(partial(_probe_timezone, parsed.probe_result), parsed.probe_result, parser)
    if parsed.update_probe:
        return _run_probe(partial(_probe_updates, parsed.probe_result), parsed.probe_result, parser)
    if parsed.gui_probe is not None:
        if parsed.gui_probe < 0:
            parser.error("--gui-probe must be non-negative")
        return _probe_interface(parsed.gui_probe)
    if parsed.lock_probe is not None:
        if parsed.lock_probe < 0:
            parser.error("--lock-probe must be non-negative")
        return _run_probe(
            partial(_hold_lock, arguments, parsed.lock_probe, parsed.probe_result), parsed.probe_result, parser,
        )
    return _run_application(arguments, getattr(parsed, "icon", None))


def _show_startup_failure(error: Exception, *, restart: bool = False) -> int:
    """Explain in a window why the application cannot run; a desktop icon has no terminal."""
    message = storage_error_message(error)
    if not is_user_text(message):
        message = "Подробиці записано в журналі."
        if not restart:
            message = f"Не вдалося запустити програму. {message}"
    if restart:
        message = f"Не вдалося перезапустити програму. {message}\nЗапустіть її знову: відкриється попередня база даних."
    # Keep a reference while the dialog runs: Qt destroys an unowned application.
    _application = create_qt_application([sys.argv[0]])
    QMessageBox.critical(None, "UtilityTracker", message)
    return 2


def _start_apart() -> None:
    """Make the next process an application of its own, not a helper of this packaged one."""
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"


def _start_again(argv: list[str]) -> int:
    """Start the application with other arguments once this one has released its database."""
    if is_packaged():
        command = [sys.executable, *argv[1:]]
        _start_apart()
    else:
        command = [sys.executable, *argv]
    if sys.platform == "win32":
        subprocess.Popen(command)
        return 0
    os.execv(command[0], command)


def _apply_update(installer: UpdateInstaller, argv: list[str]) -> int:
    """Install a prepared update and start it once this process has released its database.

    Another process may have opened a database since the copy was made. Then nothing is applied.
    """
    _start_apart()
    try:
        with ExitStack() as held:
            guard = held.enter_context(SQLiteBackups().sole_process())
            installer.apply(argv[1:], replaced=guard.release)
            # Unless the installer has released the guard, no other process may start before this one ends.
            _held_until_exit.append(held.pop_all())
        return 0
    except OtherProcessError:
        reason = UpdateFailure.OTHER_WINDOWS
    except UpdateError as error:
        reason = error.reason
    except OSError:
        LOGGER.exception("The databases open elsewhere could not be determined")
        reason = UpdateFailure.NOT_REPLACED
    LOGGER.error("The update was not applied: %s", reason.value)
    # Keep a reference while the dialog runs: Qt destroys an unowned application.
    _application = create_qt_application([sys.argv[0]])
    QMessageBox.critical(None, "UtilityTracker", update_not_applied_message(reason))
    return 2


def _run_application(arguments: list[str], launcher_icon: str | None) -> int:
    """Run the database, backups and settings that the GTK application also uses."""
    restarts: list[list[str]] = []
    updates: list[UpdateInstaller] = []
    try:
        code = run_desktop(
            [sys.argv[0], *arguments], working_database_path,
            partial(QtDesktop, icon=lambda: _application_icon(launcher_icon), install=updates.append),
            settings=SettingsStore(), restart=restarts.append,
        )
        if updates:
            return _apply_update(updates[-1], restarts[-1])
        return _start_again(restarts[-1]) if restarts else code
    except Exception as error:
        LOGGER.exception("Could not run the application")
        return _show_startup_failure(error, restart=bool(restarts))
    finally:
        for installer in updates:
            installer.discard()


if __name__ == "__main__":
    setup_logging()
    raise SystemExit(main())
