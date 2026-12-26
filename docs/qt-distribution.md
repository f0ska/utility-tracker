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
These checks cover the portable delivery model; they do not establish acceptance
of an installer or a successful release run.

## Delivery implementation and CI gates

`qt_packaging.py` is the inventory of the tracked resources in both the source tree and a
package. `paths.py` owns the bundle root of a package, and the file name and location of the
Google client, which is not tracked. The Windows delivery is a PyInstaller `onedir` layout
archived as a portable ZIP; the Linux delivery is built inside an Ubuntu 22.04 container as
an AppImage. `qt_delivery/package_common.py` owns what both contain: the PyInstaller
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

An AppImage that may be replaced installs the offered version on the user's commands. Every other
package opens the release page in the browser.

- It may be replaced when it is a file of the user in a writable directory and no other account can
  change the file, its directory or a directory above. Each of them belongs to the user or root and
  is not writable by others. A sticky directory is allowed, and so is write access of the user's
  private group without an access list.
- «Встановити» reads the release of the shown version, also when a newer one exists by then, and
  downloads `UtilityTracker-x86_64.AppImage` into a private file beside the running one. The file
  counts only with the size and the SHA-256 digest that the release states, so a release asset
  without a digest cannot be installed.
- «Перезапустити» copies the open database to `update-backups` in the application data directory
  while the window takes no input. After the program has released its locks it replaces the file in
  one step and starts it as a new process, with `--appimage-extract-and-run` when it ran without a
  mount itself.
- While another process has a database open nothing is copied or replaced.
- A failure at any step leaves the old AppImage in place and removes the private file.

The time and the result of the last check are in `updates.json` in the application state
directory. An unreadable file counts as absent.

### Linux menu entry

Only an AppImage offers «Додати в меню програм» in the settings, and only this command writes the
entry: `applications/io.github.f0ska.utilitytracker.desktop` under `$XDG_DATA_HOME`, the file that
`install_desktop_entry.sh` writes too. `adapters/linux_menu.py` owns its content.

- The entry starts the file in `$APPIMAGE`, with `--appimage-extract-and-run` when the program ran
  without a mount.
- A path with `%` is started through `/bin/sh`. GLib looks for the program of an entry before it
  reads `%%` as `%`, so it would not show the entry.
- The settings compare the entry with the command of the running program. After a move, or a start
  in the other mode, they offer the command again.
- An installed icon stays; without one the light icon is installed.

### Notices and file manifest

The notices are in `UtilityTracker/licenses` of the ZIP and in
`usr/share/licenses/UtilityTracker` of the AppImage:

- `distributions/<name>/`: `METADATA` and every licence file of each Python distribution in the
  build environment, build tools and vendored packages included, at its relative path. A
  distribution without a licence text stops the build. PySide6-Essentials and shiboken6 are the
  exception, because their wheels have no LGPL or GPL text.
- `qt/`: the LGPL-3.0 and GPL-3.0 texts for these two.
- `python/`: the licence of the Python interpreter.
- `appimage-runtime/`, only in the AppImage: the texts of the runtime that starts it and of the
  libraries linked into it.
- `FILES.sha256`: the path and SHA-256 of every file in the program directory. It describes the
  build; the application does not read it, so Qt libraries stay replaceable. Check it in the
  program directory with `sha256sum -c`.

The texts of `qt/` and `appimage-runtime/` are tracked in `qt_delivery/licenses` with their
sources and hashes. A missing or changed text stops the build.

`python -m qt_delivery.verify_notices [--appimage] SITE_PACKAGES NOTICES` searches the installed
files and the tracked texts on its own and lists every missing, different and surplus file of
`distributions/`, `qt/` and `appimage-runtime/`, and a missing `python/` licence. With `--appimage` the
runtime texts are required; without it any of them is surplus. The workflow runs it against the
unpacked final ZIP and AppImage.

Notices of the native libraries copied from Ubuntu into the AppImage and of the libraries inside
the Python interpreter are not collected. This is an engineering inventory; release owners must
still complete legal and compliance review before publication, including the source offer for the
libfuse in the AppImage runtime.

### Build inputs

`qt_delivery/tool-pins.env` is the single source for the public delivery-tool
pins. It fixes the Linux builder to the official `ubuntu` linux/amd64 image
digest, the AppImage tool to release 1.9.1, the AppImage runtime, and the CPython 3.12
builds of python-build-standalone for both platforms. CI verifies the exact
SHA-256 of each download before using it. A versioned release URL alone is not
treated as immutable. A new AppImage runtime needs its components read again and
`qt_delivery/licenses/appimage-runtime` updated.

`qt_delivery/build-requirements.txt` locks the Python packages of both builds with versions and
hashes. The test job installs it too. [README](../README.md#packaged-builds) has the command that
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

Pull requests build and test without publication. Branch pushes upload the
tested artifacts for 14 days. Tags matching `v*` build, but only a pushed
tag with an exact `vMAJOR.MINOR.PATCH` name is a release. The `release-gate` job decides this before
the builds start; a branch of that name only builds.

The workflow definitions establish implemented checks, not evidence that the
latest run passed.

### Release

A release tag prepares a draft release; the owner publishes it. The `release` job downloads the
already tested artifacts of its run and creates the draft with exactly the ZIP and the AppImage,
without rebuilding. It only creates: it never changes, deletes or publishes an existing release.

Before publishing the draft:

1. Check that its `release` job succeeded. Never publish the draft of a failed job: its files may
   be incomplete.
2. Record the CI run of the tag and its artifact results.
3. Accept both packages of the draft on clean machines, including export, clipboard, dialogs,
   desktop integration and a real Google Drive connection.
4. Complete the final legal review.
5. Immediately before publishing, check that the tag still points to the commit of the recorded
   CI run.
6. When publishing, leave "Latest" on the release with the highest version: the packages offer
   only that one.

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
