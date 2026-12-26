# Qt distribution checklist

UtilityTracker uses `PySide6-Essentials==6.11.1` for its Qt desktop adapter.
The Essentials wheel supplies the required QtCore, QtGui, QtWidgets and QtTest
modules without the optional Addons package.

PySide6 community wheels are offered under LGPLv3/GPLv3. Before publishing a
packaged build:

- review the tracked MIT project license together with the intended
  distribution and bundled dependency obligations;
- include the applicable PySide6, Shiboken6 and Qt copyright and license
  notices;
- preserve dynamic linking and the user's practical ability to replace or
  relink the LGPL-covered libraries;
- do not add terms that forbid reverse engineering for debugging modifications
  to the LGPL-covered components;
- record every bundled Qt library and plugin in the release manifest;
- verify the Linux artifact on a clean system without relying on a
  host-installed `libxcb-cursor0`; source installs on Linux Mint/Ubuntu require
  that package for Qt's XCB platform plugin;
- review the final PyInstaller/AppImage layout rather than assuming that using
  the wheel alone satisfies distribution obligations.

This checklist records engineering release gates, not legal advice.

## Durable packaged storage

A packaged Qt build opens the [working database](../README.md#working-database) of an ordinary
launch, outside the artifact: `$XDG_DATA_HOME/utilitytracker/utility_tracker.db` (default
`~/.local/share/utilitytracker/utility_tracker.db`) on Linux and
`%APPDATA%/utilitytracker/utility_tracker.db` on Windows. There is no temp, artifact or
home-root fallback: with a missing or relative `APPDATA` the packaged launch stops with a
message. The writer lock is kept in the application state directory, on Windows under
`%LOCALAPPDATA%/utilitytracker/locks`, for the complete Qt event loop.

A packaged build does not search the old locations of the working database, because only
source launches used them. A file at the path of the former separate Qt database
(`utilitytracker-qt/utility_tracker.db` under the data directory, on Windows under
`%LOCALAPPDATA%`) is named in one log warning and is not opened, moved or changed.

`--lock-probe SECONDS` selects, creates when absent and locks the same database without a
window, prints `LOCK_READY <path>` and keeps the lock for the given time. It does not record
the selection. Native Windows lock lifecycle and portable ZIP re-extraction
persistence checks are implemented in the delivery workflow described below.
These checks cover the portable delivery model; they do not establish acceptance
of an installer or a successful release run.

## Delivery implementation and CI gates

`qt_packaging.py` is the authoritative inventory for source and frozen resource
locations. The Windows delivery is a PyInstaller `onedir` layout archived as a
portable ZIP; the Linux delivery is built inside an Ubuntu 22.04 container as
an AppImage. Both layouts carry the icon, the sidebar and control
icons with their licence and provenance files, the two logos, the project licence,
this notice index, and licence material copied from the exact installed PySide6-Essentials and
Shiboken6 wheels.

The delivery inventory copies each wheel's `METADATA`, every declared
`License-File`, PEP 639 `licenses/` material, and conventional licence/notice
files while preserving each distribution's relative layout beneath its own
directory. This is an engineering inventory of the files actually installed in
the build environment; release owners must still complete legal and compliance
review before publication.

The AppImage intentionally excludes the optional GTK3 Qt platformtheme plugin
(`platformthemes/libqgtk3.so`). `QT_QPA_PLATFORMTHEME=gtk3` is unsupported;
the XDG desktop-portal and XCB plugins remain bundled and verified.

`qt_delivery/tool-pins.env` is the single source for the public delivery-tool
pins. It fixes the Linux builder to the official `ubuntu` linux/amd64 image
digest and the AppImage tool to release 1.9.1; CI verifies the tool's exact
SHA-256 before making it executable. A versioned release URL alone is not
treated as immutable.

Packaging fails before assembly if the repository has no `LICENSE`. The tracked
MIT licence is included in every delivery layout; the fail-closed check remains
in place to prevent future incomplete distributions.

The GitHub Actions workflow verifies the Windows executable from an unrelated
working directory: concurrent processes contend for the real external writer
lock, then reacquire it after forced and normal shutdown. It also extracts the
portable ZIP twice and confirms both copies reuse the same `%APPDATA%`
database by committing and rereading an isolated test-only marker, with no
database, journal, WAL/SHM, or application lock in either artifact tree. The
Linux gate removes the host cursor library, starts the actual XCB plugin under
Xvfb, and checks the
application process mappings plus ELF dependency metadata for the bundled
`libxcb-cursor.so.0`.

Pull requests build and test without publication. Branch pushes upload the
tested artifacts for 14 days. Tags matching `v*` build, but only exact
`vMAJOR.MINOR.PATCH` tags enter the release job; that job downloads the already
tested artifacts and uploads them with clobber, without rebuilding.

The workflow definitions establish implemented checks, not evidence that the
latest run passed. Before publication, record the relevant CI run and artifact
results, clean-machine manual acceptance (including export, clipboard, dialogs
and desktop integration), and the final legal review.

Official references:

- https://doc.qt.io/qtforpython-6/licenses.html
- https://www.qt.io/licensing/open-source-lgpl-obligations
- https://pypi.org/project/PySide6-Essentials/
