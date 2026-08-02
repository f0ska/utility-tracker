# Utility Tracker

A small native GTK 4 desktop app for tracking household utility readings, bills, payments, and tariffs.

## Features

- Electricity, gas, gas distribution, water, and waste tracking
- Monthly readings and payment history
- Tariff and account number management
- Quick copyable report for sending meter readings
- Excel export
- Local SQLite storage
- Application log with a lightweight in-app warning banner

## Requirements

- Python 3
- GTK 4 / PyGObject
- openpyxl

Install Python dependencies:

```bash
pip install -r requirements.txt
```

On Linux, GTK/PyGObject is usually installed through the system package manager.
Xvfb is also required to run the GTK conformance suite:

```bash
sudo apt install xvfb
```

For development tools:

```bash
pip install -r requirements-dev.txt
```

Run the test suite and static type checker:

```bash
python -m unittest discover -s tests
xvfb-run -a python -m unittest \
  tests.gtk_accounts_conformance \
  tests.gtk_billing_forms_conformance \
  tests.gtk_dashboard_conformance \
  tests.gtk_details_conformance \
  tests.gtk_history_conformance \
  tests.gtk_ledger_forms_conformance \
  tests.gtk_period_form_conformance \
  tests.gtk_reporting_forms_conformance \
  tests.gtk_shell_effects_conformance \
  tests.gtk_tariffs_conformance -q
basedpyright
ruff check .
```

The type-checking scope covers framework-neutral code and tests.
Most of the legacy GTK adapter remains temporarily excluded until PyGObject
typing is configured; newly extracted framework-neutral, Dashboard, History,
Tariffs, Accounts, Details, Period Form, Billing Forms, Ledger Forms, Reporting
Forms and Shell Effects modules are checked.
The basedpyright check has no diagnostic baseline, so every diagnostic fails
the check. The repository remains in `standard` mode while strict checking is
enabled for the already-clean core modules listed in `pyproject.toml`.
The composition root exposes typed desktop capability contracts from
`application.desktop_interfaces`; the concrete `DesktopWorkflow` satisfies
their composite interface structurally. Screen adapters keep narrower local
interfaces and Qt should follow the same pattern.
Ruff enforces Python correctness checks and consistently organized imports.
The GTK conformance suite is a separate required gate because GTK widgets need
a virtual display and must not be silently skipped.

## Run

```bash
python3 app.py
```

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
python3 qt_app.py \
  --database /path/to/new-preview.sqlite3 \
  --prepare-preview-from /path/to/source.sqlite3
python3 qt_app.py
python3 qt_app.py --database /path/to/preview.sqlite3
```

Preparation refuses to overwrite an existing destination and conservatively
rejects the packaged location plus every possible GTK legacy location before it
creates backup files. Packaged Qt holds an adjacent, pathname-keyed writer lock
for its complete event loop; hardlink aliases are unsupported. Storage errors
are shown as actionable startup errors and the process exits nonzero.

On a missing production database entry, GTK and Qt show the same one-time
setup: select from the five built-in service presets and optionally enter
account numbers. It creates no readings, baselines, periods, charges, or
payments; built-in catalog and tariff defaults are system seed data, not user
financial facts. Start by entering readings for the previous month. Custom presets,
service activation lifecycle, and meter replacement are future work.

The Qt preview currently implements Dashboard, Details, History, reporting,
export, create/amend period entry, provider amounts, payments, skips, and
immutable payment reversals. Tariff and account settings are also live,
including tariff recalculation confirmation. Balance adjustments and their
immutable reversals are live as well; Qt still requires an isolated preview
database only when `--database` is supplied for preview work. No-argument Qt
uses the separate packaged database until the runtime-switch acceptance gate is
complete.

## Install Desktop Shortcut

```bash
./install_desktop_entry.sh
```

Local databases, spreadsheets, caches, and logs are intentionally ignored by git.
