# Offline household migration

The offline tool transfers supported normalized history into additive household tables
in a new isolated database copy. It preserves saved financial snapshots and ledger
facts without recalculating history. It never publishes a database, replaces a
production file or runs automatically at application startup.

## Supported input and remaining operational inputs

Use a separately obtained offline copy, with normalized schema 21 authoritative,
metering schema 2 and household schema 1. Older versions require the existing,
separately rehearsed upgrade procedure first. The tool initializes only additive
migration metadata in its destination. Unknown tables, changed supported schemas,
malformed provenance, unmapped facts and conflicting target identities reject.

An operator must review every household/account/service/channel identity, preset
component mapping, account role, current meter presence, cutover activity and
selected workspace. Account-number text does not establish identity. Supply an
explicit cutover month later than saved charges/readings. Include account-wide
financial facts, inactive definitions and the household receiving empty periods.
No production data or mapping has been inspected by the synthetic tests.

## Procedure

Close writers before making the offline source copy and retain it unchanged. Use
three distinct, previously absent destinations for inventory, preview and rehearsal.
Known GTK/packaged Qt production paths, symlink aliases and hardlink aliases are
rejected. Existing destinations are never overwritten. Keep manifests and reports
local: they contain database facts.

```sh
.venv/bin/python household_migration.py inventory --source /offline/source.db --destination /offline/inventory.db > /offline/inventory.json
.venv/bin/python household_migration.py preview --source /offline/source.db --destination /offline/preview.db --manifest /offline/manifest.json > /offline/preview.json
.venv/bin/python household_migration.py rehearse --source /offline/source.db --destination /offline/rehearsal.db --manifest /offline/manifest.json --expected-preview /offline/preview.json > /offline/result.json
```

Build manifest JSON using `core.household_migration.parse_manifest` and
`serialize_manifest`; their versioned contract rejects unknown/missing keys. Set
`source_digest` from the inventory and review all mappings. Preview records the
source/mapping digests, family dispositions, diagnostics and saved semantic oracle.
Rehearsal compares the entire saved preview before applying; changed inputs reject.
A diagnostic must be resolved explicitly before a successful apply. Diagnostic
previews make no executable target-count claim.

Manifest v3 lets a quantity-only service select `"fixed_from_first_saved_month": true`
with `cutover_method` set to `"fixed"` and `cutover_plan_id` pointing to an explicit fixed
schedule for the same provider and catalogue service. The schedule needs a rate effective
by the first day of the earliest saved charge month. If the service has no saved charges,
the rate must be effective by the first day of cutover.

The household assignment history shows the configured fixed plan starting in that month.
Cutover still controls live service activity and configuration changes. Saved charges, their original
tariff and lines, and the source reconciliation records are preserved. Omit the field to
keep the original assignment history and apply the fixed plan at cutover, even if the
schedule has an earlier rate. Manifest versions 1 and 2 keep their existing schemas.

For a valid preview, each family's `target_count` is the exact proposed number of
source-to-target identity records. It counts every service, active component and
its dated rates, ordinary quantity defaults, mapped charge-associated quantities,
and all charge/line/ledger/reversal/skip facts. Periods count once per owning
household, including ledger-only months; a period without contributors belongs to
`empty_period_household_id`. Auxiliary target configuration and metering rows
without source identity records are outside this count. Retained-only families
have zero target identities. Every source row remains archived, so `retained_count`
equals `source_count`. Reconciliation independently measures persisted identity
and archive counts and rejects any difference before completing the import.

Every copy uses SQLite read-only source access and the backup API, verifies integrity
and foreign keys, restores the backup into a temporary file, and compares restored
SQL content. Rehearsal then imports transactionally, checks reconciliation, integrity
and foreign keys, and leaves the original unchanged. Failures retain the isolated
destination for local inspection; use a new destination for the next attempt.
Successful results require zero unexplained residuals. Adapter retries on the same
completed destination recognize the identical migration rather than duplicating it;
the CLI itself always requires a new destination.

Inspect historical details, reports, Excel projections, every account settlement,
empty/input-only/payment-only months and source/target identity counts. Reopen the
rehearsal database and check first post-cutover saves and meter continuation. A
synthetic pass does not validate actual production mappings.

An imported period at or after cutover can be an unsaved placeholder when the
completed migration owns its exact household/month identity, its revision is zero
and it has no household charges. Its first ordinary public save uses current
defaults and atomically advances that same period to revision one. Failed saves
leave it retryable; successful saves, including an empty active-service set, prevent
a second initial save. Confirmed saved readings have the same preceding-calendar-month correction
window as native readings. A correction requires identifiable saved observations,
confirmed measurement coverage and the same dependency and financial checks.
Archived source facts and reconciliation records retain their original values.
The additive household schema retains established month-only payment restrictions
on frozen accounts across upgrades and restores, alongside dedicated settlement evidence.

Production publication, rollback selection and execution require a separately reviewed operational action;
this CLI has no publication command.

## Historical measurement baseline

Monthly endpoints do not prove installation or replacement events. Without explicit
continuous-history confirmation, new streams use cutover-only manual/confirmed
openings or an explicit absent state; real existing episodes retain their identity.
The operator has confirmed no historical replacements for the intended source.
Manifest v2 can explicitly select a continuous `historical_episode` with
`continuity_confirmed: true` and one of these baselines:

| Baseline | Required evidence | Opening-month measurement behavior |
| --- | --- | --- |
| `earliest_saved` | Complete exact saved earliest endpoints supplied as opening values | Earliest endpoints become the baseline; that month's consumption remains unavailable |
| `manual` | Complete operator-supplied opening values no later than the earliest saved endpoint month | Imports available endpoints from the opening month onward; fills no missing readings |
| `derived_saved_quantity` | Complete earliest endpoints plus independently saved same-month metered quantity for every channel; manifest opening values must be empty | Opening = endpoint minus saved channel consumption; imports opening-month endpoints and preserves its saved consumption |

For example, endpoint 120 and saved consumption 20 give opening 100. Quantities come
from saved metered charge lines/accepted provenance, never money divided by rates,
ordinary quantities, defaults or later months. Day/night channels require separate
quantities; shared water supply/drainage must agree without doubling. Split intervals
must be complete, nonoverlapping and compatible. Missing, conflicting, negative or
nonfinite quantities, negative derived openings and conflicting real episode evidence
reject the derived mode. Raw readings without saved quantities reject only that mode;
`earliest_saved` and `manual` remain explicit alternatives, with no automatic fallback.
All three options preserve the same saved financial outputs; migration performs no
financial recalculation. A later eligible correction updates the affected
reporting-month calculations under the ordinary reading rules. No option invents replacements,
installation dates or missing intermediate endpoints. Manifest v1 remains cutover-only.

## Retention and cleanup

Keep legacy source tables and their archived values immutable through one or two
successful post-cutover monthly cycles, comparing outputs and balances. Only after
those successful cycles may separately authorized cleanup remove old data/runtime.
Cleanup is outside this tool. Later SQLite schema upgrades or accepted feature
extensions can still be needed; they do not require repeating this bounded
legacy-to-household transfer.

## Evidence

`tests.test_household_migration_rehearsal` exercises synthetic backup, preview,
rehearsal, restore, source equality, stale preview rejection, existing destinations,
production inode aliases and foreign-key failure. `tests.test_database_safety`
exercises reusable backup and writer safety. The M1–M3 migration suites cover schema
inventory, exact historical output preservation, transactional rollback, continuous
baseline variants, ownership and idempotence. Run the focused file gate with:

```sh
.venv/bin/python -m unittest tests.test_household_migration_rehearsal tests.test_database_safety -q
```

The SQLite inventory accepts the fresh `utility_services` layout and the exact
historical ten-column layout followed by `obligation_basis` and then
`reading_account_key` added with the supported declarations. Recognition retains
the actual column order, SQL, rows and typed digests; it does not rebuild source
tables. Other column orders, altered constraints, indexes or protective triggers
remain unsupported.

### Isolated legacy continuation

Stop all writers to the migrated database before recovery. Create a separate
legacy database from the completed migration archive with an absent destination:

```bash
.venv/bin/python legacy_recovery.py --source /absolute/path/migrated.db --destination /absolute/path/legacy-restored.db
```

Keep both files. Open the recovered database in the separately kept old application.

The restored legacy facts represent the migration cutover. Later household
payments, periods, meter changes and explicit household configuration remain in
the original database and are not synchronized into the legacy continuation.
The legacy database regenerates compatibility configuration; the source archive
is not a complete backup of the migrated database. Historical deleted reading ID
high-water marks cannot be recovered from the archive.
