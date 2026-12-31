# Utility Tracker

A small native GTK 4 and Qt desktop app for tracking household utility readings, bills, payments, and tariffs.

## Features

- Electricity, gas, gas distribution, water, and waste tracking
- Monthly readings and payment history
- Tariff and account number management
- Quick copyable report for sending meter readings
- Excel export
- Local SQLite storage
- Optional copies of monthly backups on your own Google Drive
- Application log with a lightweight in-app warning banner
- Daily check for a newer version in the Windows and Linux packages

## Installation

Download a package from the [latest release](https://github.com/f0ska/utility-tracker/releases/latest).

| File | For |
| --- | --- |
| `UtilityTracker-Setup.exe` | Windows, installed for your account with «Комуналка» on the desktop and in Start |
| `UtilityTracker-windows-portable.zip` | Windows, unpacked and started from any folder |
| `UtilityTracker-x86_64.AppImage` | Linux |

On Linux, allow the AppImage to run as a program in its file properties, then
open it. On Windows, run the installer or unpack the portable archive before
starting the app. Windows may warn about the unsigned installer.

## Getting started

On first launch the app starts with an empty catalogue.

1. Create a household for your home or select an existing one.
2. In «Послуги й тарифи», add your providers and services. Set up tariffs for metered and fixed charges.
3. In «Послуги оселі», connect each service to its account. For a metered service, select a meter and record its starting readings.
4. Open «Показники» to submit readings or monthly amounts from your suppliers. The dashboard shows the charges you can review and pay.

The app remembers your selected household. Reports and Excel exports cover
only that household. See the [glossary](docs/glossary.md) for the difference
between a charge, the amount due and a payment.

## Submitting monthly readings

Use Settings to choose when monthly entry opens. The default is zero days
from the first day of the following month in Kyiv. A negative offset opens
entry earlier, and a positive offset opens it later. For example, −1 allows
December entry on December 31. Each provider can inherit the global offset or
use its own value, including an explicit zero. A service uses the offset of the
company receiving its readings when a separate submission account is configured.
Otherwise, it uses the service provider's offset.

The earliest opening date among active services opens the next reporting month
and closes the previous one. Other services become available on their own dates.
A shared meter can be entered from the earliest date of the services using it.
Changing an offset can move a field's availability date. The last opened month
remains in effect until a later month opens.

Submit the available values and return to the open month to fill the remaining
fields. A blank leaves the field as it was, and zero is a submitted value.
The dashboard shows progress for the open month.

- **Metered services** require readings for every zone of each meter.
- **Fixed charges** use the recurring amount in the tariff.
- **Monthly supplier amounts** need no tariff. Enter the amount for that month, including zero if applicable.

For metered and fixed charges, the tariff must cover the billing interval.
If a rate is missing, your readings stay saved. Correct the tariff and save
again while the month is open.

If you miss a month, the next calculation includes consumption since the last
applicable reading for that service. If you miss the first month after installing
a meter, the app uses the opening reading you recorded at installation.

## Updates

The Windows and Linux packages check GitHub daily for updates. A banner appears when a newer version is available. «Оновлення» in «Налаштування» shows the installed version and checks at once. A
launch from source and a package without a version number never look for updates. The
[working database](#working-database) stays in its place during an update.

The installed Windows app handles `UtilityTrackerApp-<version>-full.nupkg` and
`releases.win.json` automatically during updates. The `UtilityTracker-appimage-runtime-sources.tar.gz` archive contains source code for the Linux runtime. You can skip it during installation.

- **AppImage:** «Встановити» downloads and verifies the new version while you work. «Перезапустити»
  then copies the open database to `update-backups` in the application data directory, replaces the
  AppImage file and starts it again. Save open edits first and close other UtilityTracker windows.
  The app never removes these copies; restore one with «Відновити з файлу…».
- **Installed Windows program:** it is updated by the same two commands, with the same copy of the database.
  Here too save open edits and close other UtilityTracker windows first. A small window shows the
  progress while the program is replaced. If the program does not open after an update, run
  `UtilityTracker-Setup.exe` from the release page again; your data stay.
- **Portable Windows package, and an AppImage that the app cannot replace:** «Завантажити» opens the
  [release page](https://github.com/f0ska/utility-tracker/releases/latest), where you download the
  new package yourself. The app replaces an AppImage only when it is your own file in a directory
  you can write to, and no other account can change it or the directories above it.

The installed and the portable program use the same working database. Removing the installed program
in the Windows settings deletes the program and its shortcuts and keeps your data.

In an AppImage «Меню програм» in «Налаштування» has «Додати в меню програм». It adds «Комуналка» to
the application menu of your Linux account and replaces an entry of that name, also one that
[install_desktop_entry.sh](docs/development.md#install-desktop-shortcut) made. The icon you have installed stays. After
moving the AppImage add it again.

## Working database

Close the app before opening the same database in another window.

The working database is `utilitytracker/utility_tracker.db` under
`$XDG_DATA_HOME` (default `~/.local/share`) on Linux and under `%APPDATA%` on
Windows. After a restore or a switch, ordinary launches open the selected
database instead. If the data directory cannot be created or written,
the app shows an error and does not create a database anywhere else.

### Moving a database from an older source installation

Earlier versions also looked for the database in the project directory and in
`utilitytracker` under the system temp directory. The app no longer opens a
database there, unless it is the one recorded as selected. While such a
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

Packaged builds use the same working database as a launch from source. They do not search
these old locations. A database that an
earlier packaged build kept in `utilitytracker-qt` under `$XDG_DATA_HOME` (default
`~/.local/share`), or under `%LOCALAPPDATA%` on Windows, is never opened or changed: the app
logs a warning that names it. Open its data with «Відновити з файлу…» in «Налаштування».

## Backups and recovery

Open «Налаштування» to create a backup or restore from a local file, even
before selecting a household. A backup is a single SQLite file. Choose a new
destination for a manual copy. The app copies committed data in the background
and keeps manual backups until you remove them yourself.

Monthly backups are off by default. Enable them in Settings and save the
number to retain (three by default). The app creates a backup in the writable
application data directory on the first enabled startup of each Kyiv calendar
month. It uses the application state directory if the data directory is
unavailable. It retries on a later launch if creation fails. The retention limit
applies to scheduled copies, and lowering it removes excess scheduled copies.

Restore from a local backup or from the monthly backup table. The table also
lists [copies on Google Drive](#copies-on-google-drive). The app creates a
new database beside the current one and restarts with it after confirmation.
Save open edits before confirming a restart. The previous databases table
allows switching back or deleting an inactive database. When a selected
database fails to open, the startup recovery screen offers retained databases
that you can select for a return.

### Opening a separate copy from source

Launch `python3 app_gtk.py --database /absolute/path/database.sqlite3`, or
`python3 app_qt.py --database /absolute/path/database.sqlite3`,
to explicitly open a standalone database. It has its own history and monthly
schedule, shared with its restored successors. For a later explicit launch,
pass the path of the database you want to open. Ordinary launches remember
the selected database of the default workspace.

To try something without touching your data, create a copy with «Створити копію…» in
«Налаштування» and open that copy with `--database`.

### Settings and history

The app stores the theme and per-workspace backup preferences in
`utilitytracker/settings.json` under `$XDG_CONFIG_HOME` (default `~/.config`)
on Linux and under `%APPDATA%` on Windows. An existing legacy theme is used
until the first successful settings write carries it into JSON. Backup
inventories and database history live separately in the application state
directory.

### Copies on Google Drive

Click «Підключити Google Диск» in «Налаштування» and allow access in the
browser. After that the app copies the monthly backups to the folder «Комуналка» on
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

The Windows and Linux packages include the Google client of the app and need no file for
Drive. They ignore a `google-client.json` in your configuration folder. A package built
without the client works without Drive.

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

### Legacy accounting after migration

To continue legacy accounting after [household migration](docs/household-migration.md), stop applications using
the migrated database and create a separate restored database:

```bash
python3 legacy_recovery.py --source /absolute/path/migrated.db --destination /absolute/path/legacy-restored.db
```

Open the restored database in your separately kept old application. Keep both databases.
Household changes made after migration remain in the original
and must be entered separately into household accounting later.

## More information

- [Privacy policy](PRIVACY.md)
- [Running from source and contributing](docs/development.md)
- [Product ideas](docs/product-ideas.md)
- [Third-party notices](THIRD_PARTY_NOTICES.md)
