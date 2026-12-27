"""Content of every packaged build: the frozen program, its notices and its file manifest."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import sysconfig
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from importlib.metadata import Distribution, distributions
from pathlib import Path, PurePosixPath, PureWindowsPath
from shutil import copy2
from tempfile import TemporaryDirectory

from adapters.google_drive.client import read_client
from application.drive_copies import DriveError
from application.updates import parse_release_tag
from paths import GOOGLE_CLIENT_NAME, VERSION_NAME
from presentation.sidebar_icons import CONTROL_ICONS, SIDEBAR_ICONS
from qt_packaging import QT_TRANSLATION, distribution_files

NAME = "UtilityTracker"
MANIFEST_NAME = "FILES.sha256"
TRACKED_LICENSES = Path(__file__).resolve().parent / "licenses"
# Their wheels carry no licence text; licenses/qt and licenses/velopack supply it.
_TEXTS_TRACKED = frozenset({"pyside6-essentials", "shiboken6", "velopack"})
_LICENSE_NAME = re.compile(r"licen[sc]e|copying|notice|copyright", re.IGNORECASE)
_TRACKED_TEXT = re.compile(r"^\| `([^`/\\]+)` \|.*\| `([0-9a-f]{64})` \|$", re.MULTILINE)
_READ_FROM = re.compile(r"^Read from: `([^`]+)`$", re.MULTILINE)
# What each group of tracked texts was read for: a package of build-requirements.txt or a key of tool-pins.env.
_TRACKED_PINS = {
    "qt": {"pyside6-essentials", "shiboken6"},
    "python-libraries": {"LINUX_PYTHON_SHA256", "WINDOWS_PYTHON_SHA256"},
    "pyinstaller": {"pyinstaller"},
    "cryptography": {"cryptography"},
    "cffi": {"cffi"},
    "velopack": {"velopack", "VPK_SHA256"},
    "appimage-runtime": {"APPIMAGE_RUNTIME_SHA256"},
}


def require_delivery_material(root: Path) -> None:
    files = distribution_files(root)
    notices = ("LICENSE", "PROVENANCE.md")
    for path in (
        *(files.sidebar_icons / name for name in (*(Path(icon).name for icon in SIDEBAR_ICONS.values()), *notices)),
        *(files.control_icons / name for name in (*(Path(icon).name for icon in CONTROL_ICONS), *notices)),
        *files.logos, files.icon, files.windows_icon, files.license, files.third_party_notices,
    ):
        if not path.is_file():
            raise RuntimeError(f"Required delivery material is missing: {path.name}")


@contextmanager
def _google_client() -> Iterator[tuple[tuple[Path, str], ...]]:
    """Provide the Google client of the build environment as a file; no message contains its content."""
    content = os.environ.get("GOOGLE_OAUTH_CLIENT", "")
    if not content:
        if os.environ.get("GOOGLE_OAUTH_CLIENT_REQUIRED") == "true":
            raise RuntimeError("A release needs the secret GOOGLE_OAUTH_CLIENT, which is missing or empty")
        print("GOOGLE_OAUTH_CLIENT is not set: this package does not include Google Drive", flush=True)
        yield ()
        return
    with TemporaryDirectory() as directory:
        client = Path(directory) / GOOGLE_CLIENT_NAME
        # Undecodable input reaches the validation instead of an encoding error that quotes it.
        client.write_bytes(content.encode("utf-8", "surrogatepass"))
        try:
            read_client(client)
        except DriveError:
            raise RuntimeError("GOOGLE_OAUTH_CLIENT is not the client file of a Google desktop app") from None
        yield ((client, "."),)


@contextmanager
def _version() -> Iterator[tuple[tuple[Path, str], ...]]:
    """Provide the version of the release tag in the build environment as a file."""
    tag = os.environ.get("RELEASE_TAG", "")
    if not tag:
        print("RELEASE_TAG is not set: this package has no version and does not look for updates", flush=True)
        yield ()
        return
    version = parse_release_tag(tag)
    if version is None:
        raise RuntimeError(f"RELEASE_TAG is not an exact vMAJOR.MINOR.PATCH: {tag!r}")
    with TemporaryDirectory() as directory:
        path = Path(directory) / VERSION_NAME
        path.write_text(f"{version}\n", encoding="utf-8", newline="\n")
        yield ((path, "."),)


def build_program(root: Path, *platform_options: str) -> Path:
    """Freeze the Qt desktop with its resources and return the program directory."""
    require_delivery_material(root)
    files = distribution_files(root)
    resources = (
        (files.sidebar_icons, "assets/icons/lucide"),
        (files.control_icons, "assets/icons/adwaita"),
        *((logo, "assets") for logo in files.logos),
        (files.icon, "assets"), (files.license, "."), (files.third_party_notices, "."),
    )
    with _version() as version, _google_client() as client:
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--name", NAME,
            *(
                option for source, target in (*resources, *version, *client)
                for option in ("--add-data", f"{source}{os.pathsep}{target}")
            ),
            # The system may have no time-zone data of its own.
            "--collect-data", "tzdata",
            *platform_options, str(root / "app_qt.py"),
        ], cwd=root, check=True)
    program = root / "dist" / NAME
    if next(program.rglob(f"translations/{QT_TRANSLATION}.qm"), None) is None:
        raise RuntimeError(f"PyInstaller layout lacks the Qt translation {QT_TRANSLATION}.qm")
    return program


def _strict_relative(value: str) -> PurePosixPath:
    windows = PureWindowsPath(value)
    relative = PurePosixPath(value)
    if (not value or "\x00" in value or "\\" in value or windows.is_absolute() or windows.drive
            or relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts)):
        raise RuntimeError(f"Installed distribution names an unsafe licence path: {value!r}")
    return relative


def _is_license(relative: PurePosixPath) -> bool:
    if relative.suffix in {".py", ".pyc"}:
        return False
    in_licenses = any(
        parent.name == "licenses" and parent.parent.name.endswith(".dist-info") for parent in relative.parents
    )
    return in_licenses or _LICENSE_NAME.search(relative.name) is not None


def _declared_licenses(metadata: PurePosixPath, source: Path, recorded: set[PurePosixPath]) -> Iterable[PurePosixPath]:
    # Vendored packages have their own METADATA, which importlib.metadata does not list.
    vendored = Distribution.at(source.parent)
    for value in vendored.metadata.get_all("License-File") or ():
        declared = _strict_relative(value)
        found = [path for path in (metadata.parent / "licenses" / declared, metadata.parent / declared) if path in recorded]
        if not found:
            raise RuntimeError(f"Installed distribution lacks its declared License-File: {metadata.parent / declared}")
        yield from found


def _notice_files(installed: Distribution) -> set[PurePosixPath]:
    """Select the metadata and licence files of a distribution, those of vendored packages included."""
    name = installed.metadata["Name"]
    recorded = {str(item).replace("\\", "/") for item in installed.files or ()}
    metadata = {_strict_relative(item) for item in recorded if item.endswith(".dist-info/METADATA")}
    if not any(len(path.parts) == 2 for path in metadata):
        raise RuntimeError(f"Installed distribution has no METADATA: {name}")
    licenses = {_strict_relative(item) for item in recorded if _is_license(PurePosixPath(item))}
    paths = {PurePosixPath(item) for item in recorded}
    for path in metadata:
        licenses.update(_declared_licenses(path, Path(str(installed.locate_file(path))), paths))
    if not licenses and name.lower().replace("_", "-") not in _TEXTS_TRACKED:
        raise RuntimeError(f"Installed distribution has no licence text: {name}")
    return metadata | licenses


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    copy2(source, target)


def _interpreter_license() -> Path:
    root = Path(sys.base_prefix) if sys.platform == "win32" else Path(sysconfig.get_path("stdlib"))
    return root / "LICENSE.txt"


def _current_pins() -> set[str]:
    """Return every NAME==VERSION and KEY=VALUE that the packages are built from."""
    directory = Path(__file__).resolve().parent
    requirements = (directory / "build-requirements.txt").read_text(encoding="utf-8")
    tools = (directory / "tool-pins.env").read_text(encoding="utf-8")
    return {*re.findall(r"^\S+==\S+", requirements, re.MULTILINE), *re.findall(r"^\w+=.+$", tools, re.MULTILINE)}


def copy_tracked_licenses(name: str, destination: Path) -> None:
    """Copy the licence texts under licenses/NAME after checking them against their index and the current pins."""
    source = TRACKED_LICENSES / name
    index = source / "PROVENANCE.md"
    content = index.read_text(encoding="utf-8")
    read_from = set(_READ_FROM.findall(content))
    if {pin.partition("=")[0] for pin in read_from} != _TRACKED_PINS[name] or not read_from <= _current_pins():
        raise RuntimeError(f"Licence texts of {name} were not read for the current {', '.join(sorted(_TRACKED_PINS[name]))}")
    expected = dict(_TRACKED_TEXT.findall(content))
    found = {
        path.name: sha256(path.read_bytes()).hexdigest() for path in source.iterdir() if path != index
    }
    if not expected or found != expected:
        names = sorted(text for text in expected.keys() | found.keys() if expected.get(text) != found.get(text))
        raise RuntimeError(f"Licence texts of {name} do not match their index: {', '.join(names)}")
    for text in (index.name, *expected):
        _copy(source / text, destination / name / text)


def copy_notices(
    destination: Path, installed: Iterable[Distribution] | None = None, interpreter_license: Path | None = None,
) -> None:
    """Collect the notices of a build environment, by default of the running one."""
    for distribution in distributions() if installed is None else installed:
        directory = destination / "distributions" / distribution.metadata["Name"]
        if directory.exists():
            raise RuntimeError(f"Distribution is installed twice: {directory.name}")
        for path in _notice_files(distribution):
            _copy(Path(str(distribution.locate_file(path))), directory / path)
    license_text = _interpreter_license() if interpreter_license is None else interpreter_license
    if not license_text.is_file():
        raise RuntimeError("The Python interpreter has no LICENSE.txt")
    _copy(license_text, destination / "python" / license_text.name)
    for name in ("qt", "python-libraries", "pyinstaller"):
        copy_tracked_licenses(name, destination)


def write_file_manifest(program: Path, notices: Path) -> None:
    """Record the SHA-256 of every program file; nothing may change the program afterwards."""
    lines = [
        f"{sha256(path.read_bytes()).hexdigest()}  {path.relative_to(program).as_posix()}\n"
        for path in sorted(program.rglob("*")) if path.is_file() and not path.is_relative_to(notices)
    ]
    (notices / MANIFEST_NAME).write_text("".join(lines), encoding="utf-8", newline="\n")
