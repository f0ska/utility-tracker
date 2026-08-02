# Qt distribution checklist

UtilityTracker uses `PySide6-Essentials==6.11.1` for its Qt desktop adapter.
The Essentials wheel supplies the required QtCore, QtGui, QtWidgets and QtTest
modules without the optional Addons package.

PySide6 community wheels are offered under LGPLv3/GPLv3. Before publishing a
packaged build:

- choose and publish a project license compatible with the intended
  distribution;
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

The packaged Qt entry point stores its independent SQLite database outside the
artifact: `$XDG_DATA_HOME/utilitytracker-qt/utility_tracker.db` (or
`~/.local/share/utilitytracker-qt/utility_tracker.db`) on Linux, and
`%LOCALAPPDATA%/utilitytracker-qt/utility_tracker.db` on Windows. It has no temp,
artifact, `APPDATA`, or home-root fallback. The adjacent lock is retained for
the complete Qt event loop and is keyed by canonical pathname; hardlinks are
unsupported. This verifies stable path and restart persistence only—installer
update/reinstall behavior and native Windows locking remain release gates.

Official references:

- https://doc.qt.io/qtforpython-6/licenses.html
- https://www.qt.io/licensing/open-source-lgpl-obligations
- https://pypi.org/project/PySide6-Essentials/
