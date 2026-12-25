import ntpath
import os
import sys
import tempfile
from pathlib import Path

APP_ID = "io.github.f0ska.utilitytracker"
APP_DIR_NAME = "utilitytracker"
PACKAGED_QT_DIR_NAME = "utilitytracker-qt"


def project_path(*parts):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), *parts)


def _user_data_dir(environment, platform, home):
    if platform == "win32":
        base = environment.get("APPDATA") or home
    else:
        base = environment.get("XDG_DATA_HOME", "")
        if not Path(base).is_absolute():
            base = os.path.join(home, ".local", "share")
    return os.path.join(base, APP_DIR_NAME)


def user_data_dir():
    return _user_data_dir(os.environ, sys.platform, os.path.expanduser("~"))


def user_config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME", "")
        if not Path(base).is_absolute():
            base = os.path.expanduser("~/.config")
    return Path(base) / APP_DIR_NAME


def user_state_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_STATE_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "state"
        )
    return os.path.join(base, APP_DIR_NAME)


def first_writable_path(filename, directories):
    for directory in directories:
        try:
            os.makedirs(directory, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=directory, delete=True):
                pass
            return os.path.join(directory, filename)
        except OSError:
            continue

    raise OSError(f"Could not create writable path for {filename}")


def default_database_path() -> Path:
    """Locate the working database without creating or probing its directory."""
    return (Path(user_data_dir()) / "utility_tracker.db").resolve()


def old_database_paths() -> tuple[Path, ...]:
    """Locations where earlier versions could place the working database, in their search order."""
    default = default_database_path()
    candidates = (
        Path(project_path("utility_tracker.db")).resolve(),
        (Path(tempfile.gettempdir()) / APP_DIR_NAME / "utility_tracker.db").resolve(),
    )
    return tuple(path for path in dict.fromkeys(candidates) if path != default)


def database_path() -> str:
    """Return the working database location, requiring a writable data directory."""
    database = default_database_path()
    try:
        database.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=database.parent):
            pass
    except OSError as error:
        raise OSError(f"Папка даних недоступна для запису: {database.parent} ({error})") from error
    return str(database)


class PackagedDataPathError(OSError):
    """The packaged Qt runtime has no safe durable data location."""


def packaged_qt_database_path(*, environ=None, platform=None, home=None) -> Path:
    """Return the sole supported durable database path for packaged Qt."""
    environment = os.environ if environ is None else environ
    current_platform = sys.platform if platform is None else platform
    if current_platform == "win32":
        base = environment.get("LOCALAPPDATA")
        if not base:
            raise PackagedDataPathError(
                "LOCALAPPDATA is required for packaged Qt data storage"
            )
    elif current_platform.startswith("linux"):
        base = environment.get("XDG_DATA_HOME")
        if not base:
            base = home if home is not None else environment.get("HOME")
            if not base:
                raise PackagedDataPathError(
                    "HOME is required when XDG_DATA_HOME is not set"
                )
            base = os.path.join(base, ".local", "share")
    else:
        raise PackagedDataPathError("Packaged Qt storage is supported only on Linux and Windows")
    is_absolute = ntpath.isabs(base) if current_platform == "win32" else Path(base).is_absolute()
    if not is_absolute:
        raise PackagedDataPathError("Packaged Qt data location must be absolute")
    return Path(base) / PACKAGED_QT_DIR_NAME / "utility_tracker.db"


def legacy_database_candidates(
    *, environ=None, platform=None, expanded_home=None
) -> tuple[Path, ...]:
    """Enumerate possible GTK database locations without creating or probing them."""
    environment = os.environ if environ is None else environ
    current_platform = sys.platform if platform is None else platform
    expanded = expanded_home if expanded_home is not None else os.path.expanduser("~")
    # Earlier versions could also place the database in the project directory
    # or the system temp directory, and those files can still hold user data.
    candidates = (
        Path(_user_data_dir(environment, current_platform, expanded)) / "utility_tracker.db",
        Path(project_path("utility_tracker.db")),
        Path(tempfile.gettempdir()) / APP_DIR_NAME / "utility_tracker.db",
    )
    return tuple(dict.fromkeys(path.expanduser().resolve() for path in candidates))


def log_path():
    return first_writable_path(
        "app.log",
        [user_state_dir(), os.path.join(tempfile.gettempdir(), APP_DIR_NAME)],
    )


def light_icon_path() -> Path:
    return Path(project_path("assets", "icon-light.svg"))


def linux_icon_dir() -> Path:
    data_home = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data_home.is_absolute():
        data_home = Path.home() / ".local/share"
    return data_home / "icons/hicolor/scalable/apps"


def installed_linux_icon_path() -> Path:
    return linux_icon_dir() / f"{APP_ID}.svg"


def resolve_linux_icon(launcher_icon: str | None = None) -> Path:
    """Select the launcher or locally installed icon, accounting for the old default."""
    fallback = light_icon_path()
    candidate = Path(launcher_icon) if launcher_icon is not None else installed_linux_icon_path()
    try:
        if candidate.is_absolute() and candidate.is_file():
            if candidate.read_bytes() != Path(project_path("icon.svg")).read_bytes():
                return candidate
    except (OSError, ValueError):
        pass
    return fallback
