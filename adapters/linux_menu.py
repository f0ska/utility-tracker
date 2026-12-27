"""The application menu of a Linux desktop: the entry of the running AppImage and its icon."""

import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from tempfile import NamedTemporaryFile, mkstemp

from paths import (
    APP_ID,
    installed_linux_icon_path,
    light_icon_path,
    linux_data_home,
)

_HIDDEN = re.compile(r"(NoDisplay|Hidden)\s*=\s*(true|1)\s*")
_STRING_ESCAPES = str.maketrans({"\\": r"\\", "\n": r"\n", "\t": r"\t", "\r": r"\r"})


def install_light_icon() -> None:
    """Install the default icon unless one is there; raise OSError on failure."""
    target = installed_linux_icon_path()
    if os.path.lexists(target):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent) as temporary:
        temporary.write(light_icon_path().read_bytes())
        temporary.flush()
        os.fchmod(temporary.fileno(), 0o644)
        try:
            # Publish a complete file only if the installer has not won the race.
            os.link(temporary.name, target)
        except FileExistsError:
            pass


def _exec_value(command: Sequence[str]) -> str:
    """Write a command by the rules of desktop entries: quoted arguments inside an escaped string."""
    if "%" in command[0] or "=" in command[0]:
        # GLib looks for the program before it reads %% as %, and drops an entry whose program it misses.
        # The rules allow no = in the path of the program.
        command = ["/bin/sh", "-c", 'exec "$0" "$@"', *command]
    quoted = ('"' + re.sub(r'(["`$\\])', r"\\\1", argument) + '"' for argument in command)
    return " ".join(quoted).replace("%", "%%").translate(_STRING_ESCAPES)


class LinuxMenuEntry:
    """The one entry of this application in the menu of the user, started with the given command."""

    def __init__(self, command: Sequence[str]):
        self.folder = linux_data_home()
        self._path = self.folder / "applications" / f"{APP_ID}.desktop"
        self._exec = f"Exec={_exec_value(command)}"

    def is_current(self) -> bool:
        """Whether the menu already shows an entry that starts this command."""
        try:
            lines = self._path.read_text(encoding="utf-8").split("\n")
        except (OSError, ValueError):
            return False
        return self._exec in lines and not any(map(_HIDDEN.fullmatch, lines))

    def add(self) -> None:
        """Write the entry over any other of the same name; raise OSError on failure."""
        install_light_icon()
        # GIO expects a space of the icon path escaped as well.
        icon = str(installed_linux_icon_path()).translate(_STRING_ESCAPES).replace(" ", r"\s")
        try:
            content = "\n".join((
                "[Desktop Entry]",
                "Type=Application",
                "Name=Комуналка",
                "Comment=Облік показників, рахунків, оплат і тарифів",
                self._exec,
                f"Icon={icon}",
                "Terminal=false",
                "Categories=Utility;Qt;",
                "StartupNotify=true",
                f"StartupWMClass={APP_ID}",
                "",
            )).encode()
        except UnicodeEncodeError as error:
            raise OSError("A desktop entry cannot hold a path that is not UTF-8") from error
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = mkstemp(prefix=f".{APP_ID}.", dir=self._path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as target:
                target.write(content)
            temporary.chmod(0o755)
            os.replace(temporary, self._path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


def appimage_menu_entry() -> LinuxMenuEntry | None:
    """Return the entry that starts the running AppImage again; other builds have none."""
    if sys.platform != "linux":
        return None
    from .updates.appimage import running_appimage

    image = running_appimage()
    return None if image is None else LinuxMenuEntry(image.command)
