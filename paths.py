import os
import sys
import tempfile
from pathlib import Path, PureWindowsPath

APP_ID = "io.github.f0ska.utilitytracker"
APP_DIR_NAME = "utilitytracker"
GOOGLE_CLIENT_NAME = "google-client.json"
VERSION_NAME = "VERSION"


def project_path(*parts):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), *parts)


def is_packaged() -> bool:
    """Whether this process runs from a built package instead of the source tree."""
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """Directory with the bundled files of a package, or the source tree."""
    source = Path(project_path())
    return Path(getattr(sys, "_MEIPASS", source)) if is_packaged() else source


def package_version() -> str | None:
    """Version the builder recorded in this package; None for a source launch and a build without one."""
    if not is_packaged():
        return None
    try:
        return (bundle_root() / VERSION_NAME).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None


def _windows_app_data() -> str:
    base = os.environ.get("APPDATA", "")
    if is_packaged() and not PureWindowsPath(base).is_absolute():
        raise OSError("Не знайдено папку даних користувача Windows: змінна APPDATA відсутня або неповна.")
    return base or os.path.expanduser("~")


def _local_app_data() -> str:
    for name in ("LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(name, "")
        # A relative folder would give each working directory its own locks.
        if PureWindowsPath(base).is_absolute():
            return base
    return os.path.expanduser("~")


def user_data_dir() -> str:
    if sys.platform == "win32":
        base = _windows_app_data()
    else:
        base = os.environ.get("XDG_DATA_HOME", "")
        if not Path(base).is_absolute():
            base = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, APP_DIR_NAME)


def user_config_dir() -> Path:
    if sys.platform == "win32":
        base = _windows_app_data()
    else:
        base = os.environ.get("XDG_CONFIG_HOME", "")
        if not Path(base).is_absolute():
            base = os.path.expanduser("~/.config")
    return Path(base) / APP_DIR_NAME


def google_client_path() -> Path:
    """Locate the OAuth client file: a package has its own and ignores a user's file."""
    return (bundle_root() if is_packaged() else user_config_dir()) / GOOGLE_CLIENT_NAME


def user_state_dir():
    if sys.platform == "win32":
        base = _local_app_data()
    else:
        base = os.environ.get("XDG_STATE_HOME", "")
        if not Path(base).is_absolute():
            base = os.path.join(os.path.expanduser("~"), ".local", "state")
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


def former_packaged_qt_database_path() -> Path:
    """Locate the separate database that packaged Qt builds used before the shared one."""
    base = _local_app_data() if sys.platform == "win32" else os.path.dirname(user_data_dir())
    return Path(base) / "utilitytracker-qt" / "utility_tracker.db"


def legacy_database_candidates() -> tuple[Path, ...]:
    """Enumerate possible working database locations without creating or probing them."""
    return (default_database_path(), *old_database_paths())


def log_path():
    return first_writable_path(
        "app.log",
        [user_state_dir(), os.path.join(tempfile.gettempdir(), APP_DIR_NAME)],
    )


def light_icon_path() -> Path:
    return Path(project_path("assets", "icon-light.svg"))


def linux_data_home() -> Path:
    data_home = Path(os.environ.get("XDG_DATA_HOME", ""))
    return data_home if data_home.is_absolute() else Path.home() / ".local/share"


def linux_icon_dir() -> Path:
    return linux_data_home() / "icons/hicolor/scalable/apps"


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
