# Utility Tracker

A small native GTK 4 and Qt desktop app for tracking household utility readings, bills, payments, and tariffs.

## Features

- Electricity, gas, gas distribution, water, and waste tracking
- Monthly readings and payment history
- Tariff and account number management
- Quick copyable report for sending meter readings
- Excel export
- Local SQLite storage
- Optional copies of monthly backups on your own Google Drive (GTK)
- Application log with a lightweight in-app warning banner

## Requirements

- Python 3
- GTK 4 / PyGObject and libadwaita >= 1.2 (`Adw` GI namespace)
- openpyxl
- keyring, which keeps the Google Drive authorization in the system password
  storage (Secret Service, such as GNOME Keyring, or Windows Credential Manager)

Install Python dependencies:

```bash
pip install -r requirements.txt
```

On Linux, GTK/PyGObject is usually installed through the system package manager.
The GTK conformance suite also requires Xvfb, a D-Bus session and
`xwininfo` from `x11-utils` to identify windows during native UI checks.

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 xvfb dbus-daemon x11-utils
```

For development tools:

```bash
pip install -r requirements-dev.txt
```

Run the test suite and static type checker:

```bash
python -m unittest discover -s tests
dbus-run-session -- xvfb-run -a env GTK_A11Y=test G_DEBUG=fatal-warnings PYTHONWARNINGS=error python -m unittest discover -s tests -p 'gtk_*_conformance.py' -q
basedpyright
ruff check .
lint-imports --no-cache
```

The type-checking scope covers framework-neutral code and tests.
Most of the legacy GTK adapter remains temporarily excluded until PyGObject
typing is configured; newly extracted framework-neutral, Dashboard, History,
Details, Period Form, Billing Forms, Ledger Forms, Reporting
Forms and Shell Effects modules are checked.
The basedpyright check has no diagnostic baseline, so every diagnostic fails
the check. The repository remains in `standard` mode while strict checking is
enabled for the already-clean core modules listed in `pyproject.toml`.
The application owns the typed desktop capability contracts in
`application.desktop.interfaces` and the ready-to-render screen models.
`composition` wires the concrete desktop workflow to the SQLite adapters and
injects the shared quick-report formatter from `presentation`. GTK and Qt
independently consume the shared presentation and application contracts.
`presentation.navigation` owns the routes, their availability and the refresh order
of both main windows, and `presentation.palette` their colours.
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
narrow metering, household and catalogue reader contracts. The architecture
tests also check standalone modules, package initializers, imports used only
for type checking and explicit import cycles. Each launcher loads its own
toolkit, and the shared builders and the launch and backup session stay toolkit-free.
Migration, recovery and delivery have separate entry paths.
The GTK conformance suite is a separate required gate because GTK widgets need
a virtual display and must not be silently skipped. The suite uses GTK's test
accessibility backend. Native GTK and GLib warnings and critical messages fail
the run. Python starts with warnings treated as errors in both the test runner
and its child processes.

GTK data-entry forms follow the [shared form design](docs/form-design.md).
It also describes the look both desktops share.

## Run

```bash
python3 app_gtk.py
```

### Working database

The working database is `utilitytracker/utility_tracker.db` under
`$XDG_DATA_HOME` (default `~/.local/share`) on Linux and under `%APPDATA%` on
Windows. After a restore or a switch in GTK, ordinary GTK launches open the
selected database instead. If the data directory cannot be created or written,
the app shows an error and does not create a database anywhere else.

Earlier versions also looked for the database in the project directory and in
`utilitytracker` under the system temp directory. The app no longer opens a
database there, unless it is the one recorded as selected in GTK. While such a
file exists and the working location is empty, the app asks you to relocate it.
Close the app and run:

```bash
python3 relocate_database.py
```

The command copies the working database to the new location, verifies the copy
and selects it. Monthly backups and their schedule are kept. The old file stays
unchanged and is listed among the previous databases. It still holds your data
until you delete it. Running the command again changes nothing.

The command never replaces an existing file in the new location. If the app or
the command reports files in both locations, decide which one you need:

- to keep the file in the new location, move the old file elsewhere and start the app;
- to use the old file, move the file in the new location elsewhere and run the
  command. Do the same after an interrupted relocation.

### Demo workspace

Open the app on a fictional household with several months of readings, bills and
payments:

```bash
python3 demo_workspace.py
python3 demo_workspace.py --qt
python3 demo_workspace.py --recreate
```

GTK opens by default, also while the ordinary app is running. The demo keeps its
database, settings, backups and log in `utilitytracker-demo` under the system
temp directory, so it never uses your working database. The next launch reopens
the same demo, including a database restored in it. `--recreate` deletes the
demo and creates a new one. It is refused while the demo is open. The system may
clear the demo after a reboot.

### GTK backups and recovery

Open «Налаштування» to create a backup or restore from a local file, even
before selecting a household. A backup is a single SQLite file. Choose a new
destination for a manual copy. The app copies committed data in the background
and keeps manual backups until you remove them yourself.

Monthly backups are off by default. Enable them in Settings and save the
number to retain (three by default). GTK creates a backup in the writable
application data directory on the first enabled startup of each Kyiv calendar
month. It uses the application state directory if the data directory is
unavailable. It retries on a later launch if creation fails. The retention limit
applies to scheduled copies, and lowering it removes excess scheduled copies.

Restore from a local backup or from the monthly backup table. The table also
lists [copies on Google Drive](#copies-on-google-drive). GTK creates a
new database beside the current one and restarts with it after confirmation.
Save open edits before confirming a restart. The previous databases table
allows switching back or deleting an inactive database. When a selected
database fails to open, the startup recovery screen offers retained databases
that you can select for a return.

Launch GTK with `python3 app_gtk.py --database /absolute/path/database.sqlite3`
to explicitly open a standalone database. It has its own history and monthly
schedule, shared with its restored successors. For a later explicit launch,
pass the path of the database you want to open. Ordinary launches remember
the selected database for the default GTK workspace.

GTK stores the theme and per-workspace backup preferences in
`utilitytracker/settings.json` under `$XDG_CONFIG_HOME` (default `~/.config`)
on Linux and under `%APPDATA%` on Windows. An existing legacy theme is used
until the first successful settings write carries it into JSON. Backup
inventories and database history live separately in the application state
directory.

### Copies on Google Drive

Click «Підключити Google Диск» in «Налаштування» and allow access in the
browser. After that GTK copies the monthly backups to the folder «Комуналка» on
your Drive:

- On each launch, after the monthly step, it uploads the retained monthly
  backups whose month is missing on Drive. This needs monthly backups to be
  enabled. A failed upload is retried on the next launch.
- «Скопіювати зараз» stores the current database as this month's copy and
  replaces the copy of this month already on Drive.
- Drive keeps one copy per month and the same number of copies as the monthly
  schedule. Older copies go to the Drive trash.

The copies contain the whole database without added encryption. See the
[privacy policy](PRIVACY.md).

Drive is offered only on ordinary launches, not with `--database` or in the demo
workspace. The Google authorization is kept in the system password storage, so
connecting needs `keyring` and, on Linux, an unlocked Secret Service.

When run from source, the app needs the OAuth client file of a Google Cloud
desktop app with the Drive API enabled. Save it as `google-client.json` in
`utilitytracker` under `$XDG_CONFIG_HOME` (default `~/.config`). Do not commit
it. A new installation from source needs the same client file before it can
connect, otherwise it may not see the copies made earlier.

The backup table is one list of the monthly copies on this computer and the
copies on Drive. «Де зберігається» shows where each copy is:

- «На комп'ютері» and «На Диску»: a copy with the same content and month in both
  places takes one row, otherwise each copy has its own row and date.
- «Інша інсталяція»: the copy was made by another installation of the app under
  the same Google account, including one on this computer before the system was
  reinstalled.

To move to a new installation, connect the same Google account there and click
«Відновити…» in the row of the copy you need. The app downloads and verifies the
copy, asks for confirmation and restarts with it. The current database stays
among the previous databases. The app never downloads or restores a copy by
itself.

The app never replaces or removes copies of another installation. When you no
longer need them, delete them in Drive yourself.

You can also download a copy from Drive in the browser and open it with
«Відновити з файлу…». This works without connecting Drive in the app.

«Відключити» revokes the access for the whole Google account, so other computers
with this account must connect again. The copies stay on Drive.

### Legacy accounting and Qt

To continue legacy accounting after household migration, stop applications using
the migrated database and create a separate restored database:

```bash
python3 legacy_recovery.py --source /absolute/path/migrated.db --destination /absolute/path/legacy-restored.db
```

Open the restored database in your separately kept old application. Keep both databases.
Household changes made after migration remain in the original
and must be entered separately into household accounting later.

The Qt adapter has a separate dependency set. With no arguments it uses its
own durable packaged-runtime database (Linux: `$XDG_DATA_HOME/utilitytracker-qt`
or `~/.local/share/utilitytracker-qt`; Windows: `%LOCALAPPDATA%/utilitytracker-qt`).
It never imports GTK data automatically. An explicit `--database` still opens
an isolated preview copy:

On Linux Mint/Ubuntu, install the native XCB cursor dependency used by Qt:

```bash
sudo apt install libxcb-cursor0
```

```bash
pip install -r requirements-qt.txt
python3 app_qt.py \
  --database /path/to/new-preview.sqlite3 \
  --prepare-preview-from /path/to/source.sqlite3
python3 app_qt.py
python3 app_qt.py --local-database
python3 app_qt.py --database /path/to/preview.sqlite3
```

Preparation refuses to overwrite an existing destination and conservatively
rejects the packaged location plus every possible GTK legacy location before it
creates backup files. Packaged Qt holds an adjacent, pathname-keyed writer lock
for its complete event loop; hardlink aliases are unsupported. Storage errors
are shown as actionable startup errors and the process exits nonzero.

For a new database, GTK opens the household catalogue and lets you create or
select a household. Qt first-run setup stages a selected household with its name,
address, named services, optional account numbers, tariff rates and explicit meter
presence and opening values. A missing
meter creates no episode. Setup publishes through restrictive staging and the shared
writer lock, creating no period, charge, payment or opening-money fact.

The household selector restores a saved selection when that household is active.
Otherwise the desktop prompts you to select or create a household. Accounting
operations become available after selection. Creating or selecting a household
does not import historical data. «Послуги оселі», «Рахунки», «Тарифи» and «Лічильники» provide
instance configuration, historical-account settlement, shared-plan preview/correction,
defaults and month-effective lifecycle operations. Household reports/Excel retain
frozen saved identities and exclude other households. See the
[household contract](docs/household-integration-spec.md).

Source Qt mode (`--local-database`) opens the [working database](#working-database)
location and takes the same process-lifetime writer lock as GTK. Close a running
GTK or local-mode Qt window before opening the same file. After a GTK restore or
switch, Qt local mode continues to open that location, which can hold a
different file. Deleting the inactive original can cause Qt to create a new
local database there. Qt local mode is also refused after an interrupted
relocation until the relocation is completed. Packaged Qt storage is outside GTK backup management.
Qt `--database` opens an isolated preview and refuses packaged and local
production paths, including GTK restore siblings.

The Qt adapter currently implements Dashboard, Details, History, reporting,
export, create/amend period entry, provider amounts, payments, skips, and
immutable payment reversals. Tariff and account settings are also live,
including shared-plan correction previews. Qt follows the theme saved by GTK and shows
new log warnings above the page. Balance adjustments and their
immutable reversals are live as well.

In a household workspace, create/select an owned stream and bind the explicit
service instance in «Лічильники». Install/remove uses manual complete channel values
and a trusted automatic operation month. «Послуги оселі» disables after the final active
month and resumes at an explicit month; a collection gap requires fresh openings,
while an actively shared stream preserves its episode. Provider bills/payments stay
available without an installed meter. Payment and submission accounts change through
separate month-effective assignments; old accounts retain their own debt/credit.

Production migration, identity editing and deletion, and retrospective episode
correction remain separate work. See
[the meter specification](docs/meter-replacement-spec.md).

Remaining integration boundaries and unaccepted product options are recorded in
[remaining integration work](docs/remaining-integration-work.md).

## Install Desktop Shortcut

```bash
./install_desktop_entry.sh
./install_desktop_entry.sh qt
./install_desktop_entry.sh --icon dark
./install_desktop_entry.sh qt --icon auto
```

The default (or explicit `gtk`) installs GTK. `qt` installs source Qt in
`--local-database` mode.

The installer defaults to the light icon. Use `--icon light` or `--icon dark`
to choose it explicitly. With `--icon auto`, the installer reads the current
desktop preference from the XDG Desktop Settings portal and uses light if no
preference is available. The selected icon stays in place until you rerun the
installer.

Local databases, spreadsheets, caches, and logs are intentionally ignored by git.

Keep `assets/icons/gtk` with the GTK launcher. Qt distributions include their
sidebar icons from `assets/icons/lucide`, control icons from `assets/icons/adwaita` and
the two logos automatically.
