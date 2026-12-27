"""Compare the notices of a finished package with their sources.

These are the site-packages directory it was built from and the texts tracked in licenses. The
notices of the Ubuntu packages exist only in the build container: their list must have a text for each.
This check walks the files itself. It shares no code with the collector in
package_common and does not read RECORD, so that a file the collector misses is found here.
"""
from __future__ import annotations

import argparse
import re
import sys
from email.parser import BytesParser
from pathlib import Path

NAME_PARTS = ("license", "licence", "copying", "notice", "copyright")
TRACKED_LICENSES = Path(__file__).resolve().parent / "licenses"


def expected_files(site_packages: Path) -> tuple[dict[str, Path], list[str]]:
    """Return the licence and metadata files by relative path, and the declared but absent ones."""
    expected: dict[str, Path] = {}
    absent = []
    for path in site_packages.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(site_packages)
        name = relative.as_posix()
        if path.name == "METADATA" and path.parent.name.endswith(".dist-info"):
            expected[name] = path
            for declared in BytesParser().parsebytes(path.read_bytes()).get_all("License-File", []):
                found = [text for text in (path.parent / "licenses" / declared, path.parent / declared) if text.is_file()]
                expected.update((text.relative_to(site_packages).as_posix(), text) for text in found)
                if not found:
                    absent.append(f"{relative.parent.as_posix()}/{declared}")
        elif path.suffix not in (".py", ".pyc") and (
            any(part in path.name.lower() for part in NAME_PARTS) or ".dist-info/licenses/" in name
        ):
            expected[name] = path
    return expected, absent


def _files(directory: Path) -> dict[str, Path]:
    return {
        path.relative_to(directory).as_posix(): path for path in directory.rglob("*") if path.is_file()
    }


def _tracked_problems(name: str, expected: dict[str, Path], notices: Path) -> list[str]:
    found = _files(notices / name)
    return [
        *(f"missing: {name}/{text}" for text in expected.keys() - found.keys()),
        *(f"surplus: {name}/{text}" for text in found.keys() - expected.keys()),
        *(
            f"different: {name}/{text}" for text in expected.keys() & found.keys()
            if expected[text].read_bytes() != found[text].read_bytes()
        ),
    ]


def _system_problems(notices: Path) -> list[str]:
    listing = notices / "system" / "PACKAGES.md"
    packages = re.findall(r"^\| `([^`]+)` \|", listing.read_text(encoding="utf-8"), re.MULTILINE) if listing.is_file() else []
    texts = [listing.with_name(package) / "copyright" for package in packages]
    if not texts:
        return ["missing: list of the Ubuntu packages"]
    return [f"missing: system/{text.parent.name}/copyright" for text in texts if not text.is_file() or not text.stat().st_size]


def notice_problems(site_packages: Path, notices: Path, *, appimage: bool) -> tuple[int, list[str]]:
    """Return the number of expected files and every difference between them and the notices."""
    expected, absent = expected_files(site_packages)
    problems = [f"missing from the environment: {name}" for name in absent]
    unmatched = dict(expected)
    distributions = notices / "distributions"
    for path in distributions.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(distributions)
        source = unmatched.pop(Path(*relative.parts[1:]).as_posix(), None)
        if source is None:
            problems.append(f"surplus: {relative.as_posix()}")
        elif source.read_bytes() != path.read_bytes():
            problems.append(f"different: {relative.as_posix()}")
    problems.extend(f"missing: {name}" for name in unmatched)
    interpreter = notices / "python" / "LICENSE.txt"
    if not interpreter.is_file() or not interpreter.stat().st_size:
        problems.append("missing: licence of the Python interpreter")
    if not expected:
        problems.append("no distribution is installed in the given site-packages directory")
    tracked = 0
    # Only the AppImage has its runtime and the Linux wheels, and only the Windows package has Velopack.
    for name, included in (
        ("qt", True), ("python-libraries", True), ("pyinstaller", True), ("appimage-runtime", appimage),
        ("cryptography", appimage), ("cffi", appimage), ("velopack", not appimage),
    ):
        texts = _files(TRACKED_LICENSES / name) if included else {}
        problems.extend(_tracked_problems(name, texts, notices))
        tracked += len(texts)
    if appimage:
        problems.extend(_system_problems(notices))
    elif (notices / "system").exists():
        problems.append("surplus: system")
    return len(expected) + tracked, sorted(problems)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m qt_delivery.verify_notices", description=__doc__)
    parser.add_argument("--appimage", action="store_true", help="the package is the AppImage, not the Windows one")
    parser.add_argument("site_packages", type=Path)
    parser.add_argument("notices", type=Path)
    arguments = parser.parse_args()
    count, problems = notice_problems(arguments.site_packages, arguments.notices, appimage=arguments.appimage)
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"{count} expected notice files, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
