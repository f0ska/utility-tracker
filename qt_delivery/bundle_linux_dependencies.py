"""Bundle the xcb plugin's non-glibc ELF dependency closure into the AppDir."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path


SYSTEM_LIBRARIES = re.compile(r"^(libc|libm|libdl|libpthread|librt|ld-linux|libresolv|libutil)\.so")
LDD = re.compile(r"\s*(\S+) => (/(?:[^ ]+)) \(")


def dependencies(binary: Path) -> list[Path]:
    output = subprocess.check_output(["ldd", str(binary)], text=True)
    return [Path(match.group(2)) for line in output.splitlines() if (match := LDD.match(line))]


def main() -> None:
    root = Path(__file__).resolve().parents[1] / "AppDir"
    plugin = next(root.rglob("libqxcb.so"))
    destination = plugin.parent
    queue = [plugin]
    seen: set[Path] = set()
    while queue:
        binary = queue.pop()
        if binary in seen:
            continue
        seen.add(binary)
        for library in dependencies(binary):
            if SYSTEM_LIBRARIES.match(library.name):
                continue
            bundled = destination / library.name
            if not bundled.exists():
                shutil.copy2(library, bundled)
            queue.append(bundled)
    subprocess.run(["patchelf", "--set-rpath", "$ORIGIN", str(plugin)], check=True)


if __name__ == "__main__":
    main()
