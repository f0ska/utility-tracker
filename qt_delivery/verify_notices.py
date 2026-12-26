"""Compare the notices of a finished package with the site-packages directory it was built from.

This check walks the installed files itself. It shares no code with the collector in
package_common and does not read RECORD, so that a file the collector misses is found here.
"""
from __future__ import annotations

import sys
from email.parser import BytesParser
from pathlib import Path

NAME_PARTS = ("license", "licence", "copying", "notice", "copyright")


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


def notice_problems(site_packages: Path, notices: Path) -> tuple[int, list[str]]:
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
    return len(expected), sorted(problems)


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: python -m qt_delivery.verify_notices SITE_PACKAGES NOTICES", file=sys.stderr)
        return 2
    count, problems = notice_problems(Path(sys.argv[1]), Path(sys.argv[2]))
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"{count} expected notice files, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
