# Third-party notices for the Qt distribution

The packaged application contains Python packages, the Python interpreter and Qt. The
notices directory of the package is `licenses/` in the Windows program and
`usr/share/licenses/UtilityTracker/` in the AppImage:

- `distributions/`: metadata and licence files of every Python distribution installed for the
  build, copied from its wheel. They include PySide6-Essentials and Shiboken6, tzdata with the
  time-zone data, openpyxl, keyring and their dependencies, and the build tools.
- `qt/`: the LGPL-3.0 and GPL-3.0 texts for PySide6-Essentials and Shiboken6.
- `python/`: the licence of the Python interpreter.
- `appimage-runtime/`, only in the AppImage: the texts of its runtime and of the libraries
  linked into it, with their versions and sources.

- `velopack/`, only in the Windows program: the MIT text of the updater Velopack, with its source.

Qt libraries and plugins are dynamically linked and remain replaceable in both packages.
`FILES.sha256` lists the files of the program as they were built.

This file is an index, not a substitute for those shipped upstream notices.

## Lucide sidebar icons

Lucide 0.400.0, revision `c8b00be37e2fc68eb823c4ddc0d14597ac6db433`. ISC and Feather MIT attribution, full license and file provenance accompany the assets in `assets/icons/lucide/LICENSE` and `assets/icons/lucide/PROVENANCE.md`.

## Adwaita control icons

adwaita-icon-theme 50.0, GNOME Project (https://www.gnome.org). CC BY-SA 3.0 US, chosen from the offered LGPL v3 or CC BY-SA 3.0 US. The full license and file provenance accompany the assets in `assets/icons/adwaita/LICENSE` and `assets/icons/adwaita/PROVENANCE.md`.
