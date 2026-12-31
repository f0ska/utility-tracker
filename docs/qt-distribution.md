# Qt distribution checklist

UtilityTracker uses `PySide6-Essentials==6.11.1` for its Qt desktop adapter.
The Essentials wheel supplies the required QtCore, QtGui, QtWidgets and QtTest
modules without the optional Addons package.

PySide6 community wheels are offered under LGPLv3/GPLv3. Before publishing a
packaged build:

- review the tracked MIT project license together with the intended
  distribution and bundled dependency obligations;
- include the copyright and license notices of
  [every component](#notices-and-file-manifest) and say where the source of the LGPL and GPL ones is;
- keep the source archives that the notices link available as long as the packages are offered;
- preserve dynamic linking and the user's practical ability to replace or
  relink the LGPL-covered libraries;
- do not add terms that forbid reverse engineering for debugging modifications
  to the LGPL-covered components;
- keep the [file manifest](#notices-and-file-manifest) of the package, which records every
  bundled Qt library and plugin;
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
the selection. `--timezone-probe` resolves the Kyiv time zone. `--update-probe` prints
`UPDATE_READY` with the version or `none`, with `update=install` when this copy of the program can
install a newer one itself and `update=download` otherwise, and for an AppImage with `start=mounted`
or `start=extracted`; it sends no request. With `--probe-result PATH` the three
also write their result, or the error text, to that new file. An existing file there, or a
leftover `PATH.part`, stays unchanged and the probe ends with an error status. The Windows program is windowed and
may have no standard streams, so its checks read only this file, the exit status and the
database. Native Windows lock lifecycle and portable ZIP re-extraction
persistence checks are implemented in the delivery workflow described below.
They do not establish a successful release run.

## Delivery implementation and CI gates

`qt_packaging.py` is the inventory of the tracked resources in both the source tree and a
package. `paths.py` owns the bundle root of a package, and the file name and location of the
Google client, which is not tracked. The Windows delivery is a PyInstaller `onedir` layout
archived as a portable ZIP; the Linux delivery is built inside an Ubuntu 22.04 container as
an AppImage. `qt_delivery/build_windows_installer.py` makes the Windows installer from the same program
directory as the ZIP. `qt_delivery/package_common.py` owns what both contain: the PyInstaller
command, the Google client, the notices and the file manifest. The two builders own only their
platform layout.
Both layouts carry the light application icon, which is also the default of the desktop
installer, the sidebar and control icons with their licence and provenance files, the two
logos, the project licence, the notice index `THIRD_PARTY_NOTICES.md` and time-zone data, so a
system without its own resolves `Europe/Kyiv` too. The AppImage file and `UtilityTracker.exe`
show the same icon.

Both layouts also carry the translation files of Qt, which PyInstaller collects with the Qt
modules. `qt_ui/bootstrap.py` loads `qtbase_uk.qm`, the Ukrainian texts of Qt's own menus and
buttons, whatever the system language is. Without this file the build stops.

The Windows program is built with `--windowed`: Windows opens no console for it.
Start it from a local disk. On a virtio-fs folder shared with a virtual machine it stops with
`Module object for pyimod02_importers is NULL!`: the PyInstaller loader resolves its own path
first, and Python [cannot do that there](https://gitlab.com/virtio-fs/virtiofsd/-/issues/32).

On Linux PyInstaller points `LD_LIBRARY_PATH`, `QT_PLUGIN_PATH` and `QML2_IMPORT_PATH` at the
bundle. `app_qt.py` restores the user's `LD_LIBRARY_PATH` at process start. `qt_ui/bootstrap.py`
removes the other two once the Qt application exists, because Qt reads the plugin path while it is
created and keeps it. So the browser and other programs opened from the app load the system libraries
and plugins. PyInstaller does not keep the user's values of these two, so they are not restored. A
source launch changes none of the three.

### Google client

A package reads the Google client only from `google-client.json` at its bundle root, never from the
user's configuration directory. Without that file it works without Google Drive.

The builders take the content of the file from the environment variable `GOOGLE_OAUTH_CLIENT`:

- absent or empty: the package is built without Drive and the build says so;
- absent or empty with `GOOGLE_OAUTH_CLIENT_REQUIRED=true`: the build fails;
- not a client file of a Google desktop app: the build fails.

The content never appears in messages or command lines. The workflow passes the repository
secret of the same name to the two build steps of a push, and requires it for a release tag. Pull
requests build without it.

Anyone who has a package can read its client. Google does not treat the client secret of an
[installed application](https://developers.google.com/identity/protocols/oauth2) as a secret.
`dist/` and `AppDir/` of a local build contain the client too, so Git ignores the build output.

### Version and updates

A package reads its version from the file `VERSION` at its bundle root. The builders write it from
the environment variable `RELEASE_TAG`:

- absent or empty: the package is built without a version and the build says so;
- an exact `vMAJOR.MINOR.PATCH` without leading zeros: the package has this version;
- any other form: the build fails.

The workflow sets the variable only for a release tag, so the packages of branches and pull
requests have no version.

A package with a version asks the GitHub API for the release marked as "Latest" of
`f0ska/utility-tracker`, which is never a draft or a prerelease: at most once in 24 hours while a window is
open, and whenever the user clicks «Перевірити». A tag that is not an exact version offers
nothing. The address is a constant of `adapters/updates/releases.py`; no argument, setting or
environment variable changes it. A package without a version and a source launch send no
request.

An AppImage that may be replaced and the installed Windows program install the offered version on the
user's commands. Every other package opens the release page in the browser.

- It may be replaced when it is a file of the user in a writable directory and no other account can
  change the file, its directory or a directory above. Each of them belongs to the user or root and
  is not writable by others. A sticky directory is allowed, and so is write access of the user's
  private group without an access list.
- «Встановити» reads the release of the shown version, also when a newer one exists by then, and
  downloads `UtilityTracker-x86_64.AppImage` into a private file beside the running one. The file
  counts only with the size and the SHA-256 digest that the release states, so a release asset
  without a digest cannot be installed.
- «Перезапустити» copies the open database to `update-backups` in the application data directory
  while the window takes no input. After the program has released its locks it compares the private
  file with the release again, replaces the AppImage in one step and starts it as a new process, with
  `--appimage-extract-and-run` when it ran without a mount itself. The new file has the permission bits
  of the old one without write access for the group and others.
- While another process has a database open nothing is copied or replaced.
- A failure up to the replacement leaves the old AppImage in place and removes the private file.
- A new AppImage that cannot be started stays in place, and a message says so: it is the published file.
- The private file belongs to the window that prepared it, and the end of a window removes only its own.
  One that a killed process left (`.UtilityTracker-*.part`) stays until the next update is applied.

The installed Windows program follows the same steps with files of its own, see
[Windows installer](#windows-installer).

The time and the result of the last check are in `updates.json` in the application state
directory. An unreadable file counts as absent.

### Windows installer

`UtilityTracker-Setup.exe` installs for the current account, without elevation, into
`%LOCALAPPDATA%\UtilityTrackerApp` and adds the shortcuts «Комуналка» on the desktop and in Start.
[Velopack](https://github.com/velopack/velopack) makes the installer and applies updates; no build
uses its network code.

- `UtilityTrackerApp` is the package id. Never change it, and never make it `UtilityTracker`: the
  installer empties its directory, and on Windows that name is the application state directory.
- Velopack needs a version, so a build without one is packed as `0.0.1`. The program itself still
  reports none.
- The program counts as installed when Velopack finds the installation around it. The same files from
  the ZIP are the portable program.
- `qt_delivery/windows_start.py` runs before the program and before Qt. It answers the starts that the
  installer makes after an installation, an update and before a removal. A prepared update is never
  applied by a start.

`adapters/updates/windows.py` prepares an update. It downloads `releases.win.json` and
`UtilityTrackerApp-<version>-full.nupkg` of the shown version, both checked against the size and digest
of the release. The feed must describe exactly this package. The package waits in `packages` under a
private name, with the same rules as the private file of an AppImage; the files that all windows share
are not touched.

After the restart command the program checks the package again and gives it its published name in
`packages`, and the updater inside it replaces `Update.exe`. Each is written completely under a private
name and then moved in one step, so an interrupted update leaves a working updater. The download of
Velopack itself does not guarantee this and is not used. Then the program starts `Update.exe`; a failure
up to here removes the package. `Update.exe` waits for the end of the process, replaces the directory `current` and starts the new version. No other window
opens a database before the process has ended; the updater closes one that is opened after that, while
it works. When the updater cannot move the old directory away, it starts the old version. When it
cannot put the new one in place, the program is not installed any more: the user runs the installer
again and the data stay.

Removal deletes the program directory and the shortcuts. The databases in `%APPDATA%\utilitytracker`
and the state in `%LOCALAPPDATA%\utilitytracker` stay.

`python -m qt_delivery.build_windows_installer` makes the installer files from `dist/UtilityTracker` and
needs `vpk` on `PATH`. `vpk` and the Python package `velopack` always have the same version. With
`--newer DIRECTORY` it makes only an update with the next version, for the check of the installer.

### Linux menu entry

Only an AppImage offers «Додати в меню програм» in the settings, and only this command writes the
entry: `applications/io.github.f0ska.utilitytracker.desktop` under `$XDG_DATA_HOME`, the file that
`install_desktop_entry.sh` writes too. `adapters/linux_menu.py` owns its content.

- The entry starts the file in `$APPIMAGE`, with `--appimage-extract-and-run` when the program ran
  without a mount.
- A path with `%` or `=` is started through `/bin/sh`. GLib looks for the program of an entry before
  it reads `%%` as `%`, so it would not show the entry; the rules of desktop entries allow no `=` in
  the path of the program.
- The settings compare the entry with the command of the running program. After a move, or a start
  in the other mode, they offer the command again.
- An installed icon stays; without one the light icon is installed.

### Notices and file manifest

The notices are in `UtilityTracker/licenses` of the ZIP, in `licenses` of the installed Windows
program and in `usr/share/licenses/UtilityTracker` of the AppImage:

- `distributions/<name>/`: `METADATA` and every licence file of each Python distribution in the
  build environment, build tools and vendored packages included, at its relative path. A
  distribution without a licence text stops the build. PySide6-Essentials, shiboken6 and velopack are the
  exception, because their wheels have no text.
- `qt/`: the LGPL-3.0 and GPL-3.0 texts for the first two and Qt, and the texts of the components inside
  the Qt libraries, with links to the source archives.
- `python/`: the licence of the Python interpreter.
- `python-libraries/`: the texts of the libraries of the interpreter build.
- `pyinstaller/`: the text of the library in the start program.
- `velopack/`, only in the Windows program: the texts of Velopack and of the libraries linked into its
  module and its executables.
- `appimage-runtime/`, only in the AppImage: the texts of the runtime that starts it and of the
  libraries linked into it.
- `cryptography/` and `cffi/`, only in the AppImage: the texts of the libraries linked into these packages.
- `system/`, only in the AppImage: the `copyright` file of each Ubuntu package whose libraries are
  bundled, the common licence texts, and `PACKAGES.md` with versions and links to the sources.
- `FILES.sha256`: the path and SHA-256 of every file in the program directory. It describes the
  build; the application does not read it, so Qt libraries stay replaceable. Check it in the
  program directory with `sha256sum -c`.

All groups except `distributions/`, `python/` and `system/` are tracked in `qt_delivery/licenses`. The index
`PROVENANCE.md` of a group has the components, sources and hashes. Its `Read from` lines name the pins of
`tool-pins.env` and `build-requirements.txt` that the group was read for. A missing or changed text or
another pin stops the build.

The Linux build collects `system/` from its container. A library that comes neither from the Python
environment nor from exactly one Ubuntu package with a `copyright` file stops the build.

`python -m qt_delivery.verify_notices [--appimage] SITE_PACKAGES NOTICES` searches the installed
files and the tracked texts on its own and lists every missing, different and surplus file of
`distributions/` and of the tracked groups, and a missing `python/` licence. With `--appimage` the groups of
the AppImage are required, with a text for each package of `system/PACKAGES.md`, and `velopack/` is
surplus; without it the other way round. The workflow runs it against the unpacked final ZIP and AppImage and against the installed
program.

This is an engineering inventory; release owners must still complete legal and compliance review
before publication.

### Build inputs

`qt_delivery/tool-pins.env` is the single source for the public delivery-tool
pins. It fixes the Linux builder to the official `ubuntu` linux/amd64 image
digest, the AppImage tool to release 1.9.1, the AppImage runtime, the CPython 3.12
builds of python-build-standalone for both platforms, and the installer tool `vpk`. CI verifies the
exact SHA-256 of each download before using it. A versioned release URL alone is not
treated as immutable.

After a change of a pin that an index of `qt_delivery/licenses` names, read its components again as the
index describes, update the texts and then the `Read from` line. A new AppImage runtime also needs the
`*_SOURCE_URL` pins of its sources.

`qt_delivery/build-requirements.txt` locks the Python packages of both builds with versions and
hashes. The test job installs it too. [Development](development.md#packaged-builds) has the command that
generates it.

### Checks

The AppImage intentionally excludes the optional GTK3 Qt platformtheme plugin
(`platformthemes/libqgtk3.so`). `QT_QPA_PLATFORMTHEME=gtk3` is unsupported;
the XDG desktop-portal and XCB plugins remain bundled and verified.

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
`libxcb-cursor.so.0`. It also resolves the Kyiv time zone in a container without system
time-zone data. There `--update-probe` must say "download" for the AppImage on the read-only mount and
"install" for a copy in a writable directory, both started without a mount. A mounted start needs a
host with FUSE and is probed by hand.

`python -m qt_delivery.verify_windows_installer --newer DIRECTORY` checks the installer on the Windows
runner. It uses the real directories of the account and refuses one that has the program or its data,
so run it only on a disposable machine. It requires:

- the portable program reports "download";
- a silent installation adds both shortcuts, the files of the manifest and the notices, and the
  installed program reports "install" and opens the same database;
- a preparation does not touch `Update.exe` and the package of the published name, also when a second
  window has prepared the same version and ended;
- with another window open the updater is not started and that window stays;
- a package changed after its preparation is not applied;
- both refusals leave the shared files and the private files of other processes as they were;
- the installer of the product repairs a wrong package and a cut `Update.exe`, removes the private files
  of ended processes, installs the newer version and starts it with the given arguments;
- a removal deletes the program, its shortcuts and in the end the whole installation directory;
- the database and marker files in the data and state directories are unchanged after the update and
  after the removal.

Pull requests build and test without publication. Branch pushes upload the
tested artifacts for 14 days. Tags matching `v*` build, but only a pushed
tag with an exact `vMAJOR.MINOR.PATCH` name without leading zeros is a release. The `release-gate` job decides this before
the builds start; a branch of that name only builds.

The workflow definitions establish implemented checks, not evidence that the
latest run passed.

### Release

A release tag prepares a draft release; the owner publishes it. The `release` job downloads the
already tested artifacts of its run and creates the draft without rebuilding. The draft has exactly
`UtilityTracker-Setup.exe`, `UtilityTracker-windows-portable.zip`, `UtilityTracker-x86_64.AppImage`,
`UtilityTrackerApp-<version>-full.nupkg`, `releases.win.json` and
`UtilityTracker-appimage-runtime-sources.tar.gz`; without one of them the job fails. The last file has the
sources of the AppImage runtime and of the libraries linked into it. libfuse among them is under LGPL-2.1,
so keep the file on the release page as long as the AppImage of that release.
The job only creates: it never changes, deletes or publishes an existing release.

Before publishing the draft:

1. Check that its `release` job succeeded. Never publish the draft of a failed job: its files may
   be incomplete.
2. Record the CI run of the tag and its artifact results.
3. Accept the installer, the ZIP and the AppImage of the draft on clean machines, including export,
   clipboard, dialogs, desktop integration and a real Google Drive connection. For the installer check
   the shortcuts, the warning of Windows about the downloaded file, and a removal that keeps the data.
4. Complete the final legal review.
5. Immediately before publishing, check that the tag still points to the commit of the recorded
   CI run.
6. When publishing, mark the release with the highest version as "Latest": the packages offer only
   that one. Check the mark on the release page afterwards.
7. From the second release on, update the previous one through the program itself on both systems. Only
   a published release can be updated to, so this follows the publication.

When the `release` job fails:

- A draft already has the tag, or the upload failed and left an incomplete draft: delete the draft
  and re-run the job.
- A published release already has the tag: the job leaves it unchanged. Use a new version tag.
- The tag points to another commit than the packages: the job creates nothing. The run of the
  moved tag prepares the draft. If that run failed because an older draft exists, delete that
  draft and re-run its `release` job.

The `release` job alone can be repeated only while the artifacts are kept, for 14 days. After that
re-run all jobs. A repeated build job replaces its artifact of the earlier attempt.

Official references:

- https://doc.qt.io/qtforpython-6/licenses.html
- https://www.qt.io/licensing/open-source-lgpl-obligations
- https://pypi.org/project/PySide6-Essentials/
