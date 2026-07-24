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

For development tools:

```bash
pip install -r requirements-dev.txt
```

Run the test suite and static type checker:

```bash
python -m unittest discover -s tests
basedpyright
ruff check .
```

The initial type-checking scope covers framework-neutral code and tests.
The GTK adapter is temporarily excluded until PyGObject typing is configured.
Existing test typing debt is recorded in the shared basedpyright baseline, so
new diagnostics still fail the check.
Ruff enforces Python correctness checks and consistently organized imports.

## Run

```bash
python3 app.py
```

## Install Desktop Shortcut

```bash
./install_desktop_entry.sh
```

Local databases, spreadsheets, caches, and logs are intentionally ignored by git.
