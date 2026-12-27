# Third-party notices for the Qt distribution

The packaged application contains Python packages, the Python interpreter and Qt. The
notices directory of the package is `licenses/` in the Windows program and
`usr/share/licenses/UtilityTracker/` in the AppImage:

- `distributions/`: metadata and licence files of every Python distribution installed for the
  build, copied from its wheel. They include PySide6-Essentials and Shiboken6, tzdata with the
  time-zone data, openpyxl, keyring and their dependencies, and the build tools.
- `qt/`: the LGPL-3.0 and GPL-3.0 texts for Qt, PySide6 and Shiboken6, and the texts of the
  components inside them.
- `python/`: the licence of the Python interpreter; `python-libraries/`: those of its libraries.
- `pyinstaller/`: the library in the start program.
- `velopack/`, only in the Windows program: the updater Velopack and the libraries in it.
- `appimage-runtime/`, only in the AppImage: its runtime and the libraries linked into it.
- `cryptography/` and `cffi/`, only in the AppImage: the libraries in these Python packages.
- `system/`, only in the AppImage: the libraries from Ubuntu, listed in `PACKAGES.md`.

Each group except `distributions/` and `python/` has an index with the components, their versions and
sources.

## Source code of the LGPL and GPL components

- Qt, PySide6 and Shiboken6 are used under LGPL-3.0. `qt/PROVENANCE.md` links the source archives of the
  packaged version. They also have the public suffix data of QtNetwork, which is under MPL-2.0.
- The LGPL libraries from Ubuntu are conveyed under LGPL-3.0, libstdc++ and libgcc under GPL-3.0 with the
  GCC Runtime Library Exception. `system/PACKAGES.md` links the source of each package. It also states
  that the build changes the run path of the libraries in `PySide6/Qt/lib`.
- libfuse in the AppImage runtime is under LGPL-2.1. Its source and that of the runtime are in
  `UtilityTracker-appimage-runtime-sources.tar.gz` on the
  [release page](https://github.com/f0ska/utility-tracker/releases) of the same version.

Qt libraries and plugins are dynamically linked and remain replaceable in both packages.
`FILES.sha256` lists the files of the program as they were built.

This file is an index, not a substitute for those shipped upstream notices.

## Lucide sidebar icons

Lucide 0.400.0, revision `c8b00be37e2fc68eb823c4ddc0d14597ac6db433`. ISC and Feather MIT attribution, full license and file provenance accompany the assets in `assets/icons/lucide/LICENSE` and `assets/icons/lucide/PROVENANCE.md`.

## Adwaita control icons

adwaita-icon-theme 50.0, GNOME Project (https://www.gnome.org). CC BY-SA 3.0 US, chosen from the offered LGPL v3 or CC BY-SA 3.0 US. The full license and file provenance accompany the assets in `assets/icons/adwaita/LICENSE` and `assets/icons/adwaita/PROVENANCE.md`.
