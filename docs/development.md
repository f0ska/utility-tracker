# Development

Run the commands from the repository root. For the packaged app, see the
[installation guide](../README.md#installation).

## Set up the environment

The [quality workflow](../.github/workflows/qt-delivery.yml) uses Ubuntu 24.04.
Use Python 3.12 and a virtual environment that can import the system GTK bindings.

```bash
sudo apt install python3-venv python3-packaging libegl1 libxcb-cursor0
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
```

### Desktop dependencies

- Python 3
- GTK 4 / PyGObject and libadwaita >= 1.2 (`Adw` GI namespace)
- openpyxl
- keyring, which keeps the Google Drive authorization in the system password
  storage (Secret Service, such as GNOME Keyring, or Windows Credential Manager)

On Linux, GTK/PyGObject is usually installed through the system package manager.
The GTK conformance suite needs GTK 4.10 or later. It also requires Xvfb, a D-Bus session, `xwininfo` from
`x11-utils` to identify windows and ImageMagick with Pillow to inspect rendered
windows during native UI checks. The remaining packages supply the icons, the font
and the desktop commands it uses.

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 \
  xvfb xauth dbus-daemon x11-utils libgtk-4-bin librsvg2-common adwaita-icon-theme \
  fonts-ubuntu imagemagick python3-pil libglib2.0-bin
```

Install both sets of desktop dependencies and the development tools. Both requirements files include the common dependencies in `requirements.txt`.

```bash
python -m pip install -r requirements-qt.txt -r requirements-dev.txt
```

To reproduce the CI package versions in a fresh environment, install the
[locked build dependencies](../qt_delivery/build-requirements.txt) with
`python -m pip install --require-hashes -r qt_delivery/build-requirements.txt`
before installing `requirements-dev.txt`.

## Run from source

Choose one launcher.

```bash
python3 app_gtk.py
python3 app_qt.py
```

Both desktops open the same [working database](../README.md#working-database), settings, backups and
Google Drive connection. Close a running GTK or Qt window before opening the same database
in the other one: the second window only says that the database is already open.

### Demo workspace

Open the app on a fictional household with several months of readings, bills and
payments:

```bash
python3 demo_workspace.py
python3 demo_workspace.py --qt
python3 demo_workspace.py --recreate
```

The demo needs Linux. GTK opens by default, also while the ordinary app is running.
The demo keeps its database, settings, backups and log in `utilitytracker-demo` under the system
temp directory, so it never uses your working database. The next launch reopens
the same demo, including a database restored in it. `--recreate` deletes the
demo and creates a new one. It is refused while the demo is open. The system may
clear the demo after a reboot.

### Google Drive from source

When run from source, the app needs the OAuth client file of a Google Cloud
desktop app with the Drive API enabled. Save it as `google-client.json` in
`utilitytracker` under `$XDG_CONFIG_HOME` (default `~/.config`). Do not commit
it. A new installation from source needs the same client file before it can
connect, otherwise it may not see the copies made earlier.

## Checks

Run all six checks from the repository root.

```bash
python -m unittest discover -s tests
dbus-run-session -- xvfb-run -a env GTK_A11Y=test G_DEBUG=fatal-warnings PYTHONWARNINGS=error,ignore:::gi.overrides,ignore::DeprecationWarning:gi.events python -m unittest discover -s tests -p 'gtk_*_conformance.py' -q
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -p 'qt_*_conformance.py' -q
basedpyright
ruff check .
lint-imports --no-cache
```

The type-checking scope covers framework-neutral code, the Qt desktop and tests.
Most GTK modules are excluded because PyGObject typing is not configured;
`pyproject.toml` lists the GTK modules that are checked.
The basedpyright check has no diagnostic baseline, so every diagnostic fails
the check. The repository remains in `standard` mode while strict checking is
enabled for the already-clean core modules listed in `pyproject.toml`.

The GTK conformance suite requires a virtual display. Run it separately so that unit test discovery cannot silently skip it. The suite uses GTK's test
accessibility backend. Native GTK and GLib warnings and critical messages fail
the run. Python starts with warnings treated as errors in both the test runner
and its child processes. Only warnings that PyGObject raises about its own modules
`gi.overrides` and `gi.events` are ignored.
Run the Qt conformance suite separately too. It needs PySide6 from
`requirements-qt.txt` and no display.

Both desktops follow the [form design and shared look](form-design.md).

## Architecture

The application owns the typed desktop capability contracts in
`application.desktop.interfaces` and the ready-to-render screen models.
`composition` wires the concrete desktop workflow to the SQLite adapters and
injects the shared quick-report formatter from `presentation`. GTK and Qt
independently consume the shared presentation and application contracts.
`presentation.navigation` owns the routes, their availability and the refresh order
of both main windows, `presentation.entry_forms` the entry forms, quick report and
export they open, and `presentation.palette` their colours. `presentation.households`,
`presentation.catalogue`, `presentation.getting_started` and `presentation.settings` hold the
household, catalogue, guide and settings screens both desktops show, and
`presentation.startup` what they show when the database does not open. All are built from the
elements of `presentation.views`.
Native adapters own widgets, clipboard and file chooser actions.
Their export effects share the atomic file writer in `export_delivery.py`.
GTK's keyed and string dropdowns live together in `gtk_ui.controls`.

`core.service_catalogue` owns shared providers, services and tariffs. Household
policy consumes the catalogue and owns service assignments, billing-method
selection and measurement binding. The desktop facade uses the separate
`application.catalogue_storage` capability for global catalogue operations,
with context validation for supplier creation from a household account form.

Ruff checks Python correctness and import organization. Import Linter checks
package layers, adapter independence and catalogue ownership, and retains the
narrow metering, household and catalogue reader contracts. It also keeps household,
catalogue and backup rules out of `gtk_ui` and `qt_ui`; they may import only the types that
the screen models carry. The architecture
tests also check standalone modules, package initializers, imports used only
for type checking and explicit import cycles. Each launcher loads its own
toolkit, and the shared builders and the launch and backup session stay toolkit-free.
Migration, recovery and delivery have separate entry paths.

See the [household rules](household-integration-spec.md) and their
[coverage tables](verification/household-coverage.md). The
[service model](service-model.md) and [meter rules](meter-replacement-spec.md)
describe how services consume readings. Architecture decisions cover the
[desktop workflow](adr/0001-desktop-workflow-seam.md), [payment ledger](adr/0002-payment-ledger-and-immutable-history.md),
[service identity](adr/0003-household-service-identity-and-billing.md) and
[shared screens](adr/0004-shared-screens-and-navigation.md).

## Packaged builds

The Windows and Linux packages are built with the Python packages of
`qt_delivery/build-requirements.txt`, one lock file with versions and hashes for both
platforms. After changing `requirements.txt`, `requirements-qt.txt` or
`qt_delivery/build-requirements.in`, generate it again with [uv](https://docs.astral.sh/uv/)
in the repository root:

```bash
uv pip compile --universal --python-version 3.12 --generate-hashes \
  qt_delivery/build-requirements.in -o qt_delivery/build-requirements.txt
```

uv keeps the locked versions that still fit; add `--upgrade` to take newer ones. Notices of new
packages are collected by the build. A local build includes Google Drive only when the environment
variable `GOOGLE_OAUTH_CLIENT` holds the content of the client file, and has a version only when
`RELEASE_TAG` holds its release tag, such as `v1.2.3`. See the
[distribution checklist](qt-distribution.md).

## Install Desktop Shortcut

```bash
./install_desktop_entry.sh
./install_desktop_entry.sh qt
./install_desktop_entry.sh --icon dark
./install_desktop_entry.sh qt --icon auto
```

The default (or explicit `gtk`) installs GTK. `qt` installs Qt from source.

The installer defaults to the light icon. Use `--icon light` or `--icon dark`
to choose it explicitly. With `--icon auto`, the installer reads the current
desktop preference from the XDG Desktop Settings portal and uses light if no
preference is available. The selected icon stays in place until you rerun the
installer.

Local databases, spreadsheets, caches, and logs are intentionally ignored by git.

Keep `assets/icons/gtk` with the GTK launcher. Qt distributions include their
sidebar icons from `assets/icons/lucide`, control icons from `assets/icons/adwaita` and
the two logos automatically.
