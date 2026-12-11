# Architecture remediation specification

This historical specification records the architecture remediation of the
previous accounting runtime. For current checks, see the [README](../README.md).

## Status and boundaries

- Status: proposed implementation specification; writing this document does not authorize implementation or database changes.
- Correct two established structural findings: the catalog/period dependency cycle and SQLite ownership of the metering application boundary.
- Evidence is static repository inspection; no runtime defect, production-data defect, or performance regression has been demonstrated.
- Preserve persisted schemas, financial facts, historical immutability, desktop APIs, validation messages, refresh effects, and both toolkit contracts.
- Exclude household integration, production migration, UI redesign, concurrency changes, export loading, and unrelated composition cleanup.
- Carry forward [ADR-0001](adr/0001-desktop-workflow-seam.md), [ADR-0002](adr/0002-payment-ledger-and-immutable-history.md), and deferred decisions in [remaining integration work](remaining-integration-work.md).

## Current architecture and concrete evidence

| Surface | Observed ownership or coupling |
| --- | --- |
| `adapters/sqlite_catalog.py:19-169` | `SQLiteUtilityCatalog` validates and persists complete definitions and owns the catalog-save transaction. |
| `adapters/sqlite_catalog.py:138-144` | A nested import constructs `SQLiteNormalizedPeriodWorkflow` and adds a new active non-metered service to the latest period before commit. |
| `adapters/normalized_workflow.py:6,91-104,139-141` | Period persistence calls `load_utility_definition` back in the catalog writer module. |
| `adapters/sqlite_metering.py:10,33-138` | Metering also imports the catalog loader and owns shared records and errors. |
| `application/desktop_metering_contract.py:6-11` | Public desktop DTOs expose adapter-owned record types. |
| `application/desktop_metering_workflow.py:8-17,45-50` | Application policy imports the concrete SQLite implementation and persistence-defined errors. |
| `application/desktop_metering_workflow.py:283-314` | Commit policy opens `_transaction`, receives a connection, and calls `_preparation_facts`, `_activate`, `_advance`, `_install`, `_remove`, and `_activation_facts`. |
| `application/composition.py:29-89` | Both builders select the database/clock, initialize metering storage, and inject it into shared desktop policy. |

- Effective catalog cycle: catalog writer → period workflow → catalog writer; the lazy import does not remove this cycle.
- Additional effective return path: catalog writer → period workflow → metering storage → catalog writer.
- Existing atomic metering policy revalidates displayed context and values under the same write lock used for activation and episode mutation.

## Decision A: separate catalog reads from catalog saves

- Add `adapters/sqlite_catalog_reader.py` as the owner of `load_utility_definition(conn, key) -> UtilityDefinition | None`.
- Move the existing loader without changing its query scope, account lookup, active filtering, ordering, Decimal conversion, or missing-key result.
- The loader borrows the supplied connection; it never opens, initializes, commits, or rolls back a transaction.
- The reader depends on SQLite row access and existing core catalog/service types; it must not import catalog writers, normalized workflows, metering storage, or application modules.
- Update every production loader caller: catalog `get`, `list`, and `_assert_historical_definition_compatible`; period `_persist_utility`; metering `_calculate_service_period`.
- `SQLiteUtilityCatalog.save` retains validation, compatibility guards, complete definition writes, the new-service predicate, and final commit/rollback ownership.
- `SQLiteNormalizedPeriodWorkflow.add_to_latest_period` remains a transaction-borrowing period operation and retains charge persistence ownership.
- Retain its latest-period lookup, existing-charge no-op, absent-period no-op, and existing return value.
- The catalog writer may directly import the period workflow after reader extraction; remove the now-unnecessary nested import and its cycle workaround.
- No application catalog service, event bus, callback registry, or second transaction is introduced.
- Target dependency paths: catalog writer → period workflow → catalog reader; catalog writer → period workflow → metering storage → catalog reader; catalog writer → catalog reader.
- The split earns its boundary through three actual reader consumers and read-only transaction borrowing; extracting only an import alias would leave the effective cycle intact.

## Decision B: make the metering storage boundary explicit

### Records and errors

- Add `core/metering_records.py` for the eleven existing immutable records: `Household`, `Supplier`, `SupplierAccount`, `ComponentBinding`, `ServiceBinding`, `StreamSnapshot`, `MeteringComponentChoice`, `MeteringServiceChoice`, `MeteredServiceCalculation`, `PreparationMapping`, and `PreparationFacts`.
- Preserve each record's fields, defaults, frozen dataclass behavior, tuple ordering, Decimal representation, and structural equality.
- Move `MeteringStorageError`, `MeteringConflictError`, and `MeteringUnknownIdentityError` into that neutral module; preserve messages and inheritance (`ValueError`, `ValueError`, and `MeteringStorageError`, respectively).
- `db_metering.py` imports the canonical `MeteringStorageError` instead of defining another class; schema initialization continues raising the same shared exception identity.
- Keep `IncompleteMeterQuantitiesError` with the adapter's period-pricing implementation because it is outside the desktop storage contract.
- Treat `PreparationFacts.catalog` and `activation_facts` as existing opaque equality fingerprints; this correction does not redesign their row shapes or narrow freshness coverage.
- Core records may depend on existing pure core modules and the standard library; they must not depend on `db`, `db_metering`, adapters, application, or toolkit code.
- Application workflow and public metering DTOs import canonical records/errors directly; adapter types must disappear from their annotations and imports.
- Adapter and schema-module re-exports may temporarily preserve old import paths as aliases to the canonical objects; duplicate definitions or conversion wrappers are forbidden.
- Repository callers migrate to canonical imports before those temporary aliases are removed in the final implementation slice.

### Application-owned storage interface

- Add `application/metering_storage.py` containing a structural `MeteringStorage` protocol and neutral operation/result contracts.
- `DesktopMeteringWorkflow.__init__` accepts `MeteringStorage`; composition remains responsible for supplying `SQLiteMetering`.
- The protocol exposes only the sixteen operations consumed by desktop metering policy, including the new atomic operation below.
- Preserve existing signatures/results for `list_households`, `list_suppliers`, `list_supplier_accounts`, `list_streams`, `list_activations`, and `list_catalog_choices`.
- Preserve existing signatures/results for `create_household`, `create_supplier`, `create_supplier_account`, `create_stream`, `get_household`, and `get_supplier`.
- Preserve existing signatures/results for `get_service_binding`, `save_service_binding(record, *, expected)`, and `load_preparation_facts(household_id, stream_id, clock)`.
- Binding writes continue comparing the expected binding and validating ownership/source constraints atomically inside storage.
- The protocol excludes initialization, connections, SQL, private methods, period-pricing internals, and generic transaction/session access.
- This protocol expresses the existing policy/persistence responsibility boundary; it does not require a second production backend or a new generic repository framework.

### Atomic prepared operation

- Add `commit_preparation(household_id: str, stream_id: str, clock: Callable[[], date], decide: Callable[[PreparationFacts], PreparedMeterOperation]) -> MeterOperationResult` to the protocol and SQLite implementation.
- Define frozen `PreparedMeterOperation` with `action: str`, `meter_present: bool | None`, `operation_month: str`, `values: tuple[ChannelValue, ...]`, `baseline_source: str | None`, and `new_episode_id: str | None`.
- Define frozen `MeterOperationResult` with `snapshot: StreamSnapshot` and `activation_facts: tuple[tuple[object, ...], ...]`.
- `action` accepts the existing adoption/install/remove values; presence is Boolean for adoption and `None` for install/remove.
- Adoption supplies the existing absent/manual/confirmed-legacy/mixed-confirmed-legacy source spelling; other actions supply `None`.
- Installation and adoption with a meter supply an application-generated episode UUID; other operations supply `None`.
- The application callback receives only immutable facts and returns only the prepared operation; it must not call storage, perform I/O, acquire another transaction, or retain a connection.
- Application policy inside `decide` runs existing `_form`, displayed-form equality, `_validate_values`, baseline confirmation/source selection, and episode-ID selection.
- The callback retains current conflict/validation classification and messages; it does not duplicate SQLite integrity checks.
- SQLite commit recipe: open the existing `BEGIN IMMEDIATE` transaction → load fresh preparation facts with one clock sample → invoke `decide` once → apply the prepared operation → collect the result → commit.
- A storage/domain error while loading fresh facts becomes `MeteringConflictError`, preserving the desktop stale-form classification for invalidated preparation state.
- Callback exceptions propagate after rollback; application `ConflictError`/`ValidationError` remain application-owned and are not imported by the SQLite implementation.
- SQLite validates command shape/identity consistency and uses existing activation/install/remove guards and write helpers inside the held transaction.
- Adoption without a meter retains its revision increment; adoption with a meter retains activation plus installation in one transaction; removal retains same-month-reading replacement behavior.
- All failures, including a callback failure or an exception after partial SQL writes, roll back every mutation.
- Application `commit_preparation` maps the neutral result into the unchanged public `MeterCommitResult` and retains existing outer error mapping and refresh behavior.
- No SQLite connection or transaction object crosses into application policy after migration.
- A callback is justified here by policy execution under the existing lock; its constrained data-only interface hides transaction mechanics without moving month/confirmation policy into persistence.
- An exposed unit-of-work/session would enlarge the interface around storage topology; validating only before an atomic command would change the current lock/clock sequence and require additional semantic proof.

## Ownership, dependencies, and lifecycle

| Owner | Responsibility | Allowed affected dependencies |
| --- | --- | --- |
| Core records and existing calculation modules | Meaning and immutable values; consumption/billing rules | Standard library and pure core modules |
| Desktop metering workflow | Raw-input validation, automatic month, confirmation, source policy, typed UI errors/effects | Core; application DTOs and storage protocol |
| Metering storage protocol | Data-only query/mutation contract and atomic policy callback contract | Core; standard library |
| SQLite metering adapter | Consistent facts, write lock, constraints, revisions, activation/episode persistence | Core; application storage contract; SQLite/database helpers; catalog reader |
| Catalog reader | Definition reconstruction on a borrowed transaction | Core; standard library |
| Catalog writer | Definition-save transaction and new-service enrollment orchestration | Core; catalog reader; normalized period workflow; existing database helpers |
| Normalized period workflow | Charge calculation/persistence on its owned or borrowed transaction | Core; reader; metering and existing period helpers |
| Application composition | Concrete selection, initialization, dependency injection | Application components and concrete adapters |

- Keep synchronous execution in the caller's existing context; add no workers, locks, timers, or scheduling layers.
- Both composition builders retain the selected connection factory, initialization sample, live Kyiv clock, and metering initialization behavior.
- Storage objects retain their builder/application lifetime; connections and locks remain operation-scoped and are cleaned up by existing context managers.
- Prepare/read operations remain read-only and do not initialize, adopt, or mutate streams.
- Catalog definitions remain required for period calculation and metering preparation; neither adapter acquires a second connection to read uncommitted catalog writes.
- Account Ledger retains exclusive ownership of payment, skip, adjustment, and reversal commands; this change writes no financial ledger facts.

## Implementation slices and transition invariants

| Slice | Bounded delta / write surface | Focused self-check |
| --- | --- | --- |
| AR-1 | Add catalog reader; update `adapters/sqlite_catalog.py`, `adapters/normalized_workflow.py`, and `adapters/sqlite_metering.py`; extend `tests/test_sqlite_catalog.py`. | Catalog integration and dependency checks below |
| AR-2 | Add `core/metering_records.py`; update record/error ownership in `adapters/sqlite_metering.py`, `db_metering.py`, and both application metering modules; migrate affected test imports. | Metering storage/preparation tests and exception identity |
| AR-3 | Add `application/metering_storage.py`; implement atomic operation in SQLite storage; replace application private-method calls; add boundary/race/rollback tests. | Atomic operation, workflow, and activation tests below |
| AR-4 | Remove temporary aliases; finish affected test imports and architecture checks; verify both composition builders and both toolkit contracts. | Full verification commands below |

- Every slice preserves callable desktop behavior and existing schemas; no partially persisted definition, activation, or episode is an allowed intermediate state.
- AR-1 moves all production reader consumers together, including the metering path; its temporary compatibility alias must not be imported by period/metering modules.
- AR-2 permits only identity-preserving aliases, so old/new import paths still compare equal and catch the same exceptions.
- AR-3 switches atomic storage and its application caller together; the old private transaction path is removed before the slice is complete.
- AR-4 leaves concrete adapter selection for the affected metering application boundary in composition; GUI source files need no change.
- Affected existing tests include `test_metering_storage`, `test_metering_pricing`, `test_desktop_metering_workflow`, `test_metering_activation`, and `tests/parity/metering_cases.py` for canonical record/error imports where applicable.
- Other period adapters (`normalized_periods.py`, `period_editor.py`) retain concrete SQLite dependencies because their transaction-borrowing behavior is outside this application-boundary correction.

## Acceptance and executable verification

- Add `tests/test_architecture_boundaries.py` using AST imports, including function-local imports, to enforce the affected dependency rules.
- Reject adapter/`db`/`db_metering` imports in the two application metering modules and `application/metering_storage.py`; permit concrete assembly in `application/composition.py`.
- Reject outward imports from `core/metering_records.py` and writer/workflow/metering imports from the catalog reader.
- Assert period and metering loader imports target the reader, and verify the affected module graph has no catalog return path; aliasing or a nested import must not evade the check.
- Check the storage-protocol implementation with a typed assignment exercised by basedpyright; do not add runtime duck-type assertions as a substitute.
- Preserve existing fixed-service latest-period and metered-service exclusion tests in `tests/test_sqlite_catalog.py`.
- Extend catalog coverage for billed-only insertion, no-period save, inactive save, existing-service edit without enrollment, latest-of-multiple-period selection, and an existing-charge no-op.
- Inject failure after enrollment has written charges and assert that service/accounts/channels/components/rates/charge rows all roll back on the same database connection.
- Verify the extracted loader's Decimal, tariff-gap, account, channel ordering, and missing-key behavior through existing catalog/period callers.
- Extend `tests/test_desktop_metering_workflow.py` with a protocol-shaped recording storage double to exercise policy without SQLite or private adapter attributes.
- Extend real SQLite tests to prove `decide` runs once under an active write transaction with one fresh clock sample and no connection argument.
- Verify stale contexts for calendar rollover, bindings, revisions, catalog, payments/reversals, and prior-period facts still fail without writes; unrelated changes still pass.
- Preserve `tests/test_metering_activation.py` late-operation rollback and replay tests; add callback-failure rollback and partial-write failure coverage through the public operation.
- Preserve exact baseline confirmation, zero/multichannel values, absent adoption, removal/install transitions, immutable submitted months, and source-provenance outcomes.
- Preserve `tests/test_composition_storage.py` and `tests/test_metering_desktop_integration.py` behavior for both builders, selected databases, clocks, and restart without adoption.
- Run these implementation checks from the repository root with the repository development environment:

```sh
.venv/bin/python -m unittest tests.test_architecture_boundaries tests.test_sqlite_catalog tests.test_normalized_workflow tests.test_metering_storage tests.test_metering_pricing tests.test_desktop_metering_workflow tests.test_metering_activation tests.test_composition_storage tests.test_metering_desktop_integration -q
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -q
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests.qt_metering_conformance -q
xvfb-run -a .venv/bin/python -m unittest tests.gtk_metering_conformance -q
.venv/bin/basedpyright
.venv/bin/ruff check .
```

- The new architecture test is an implementation deliverable; it does not exist at specification time.
- GTK/Qt checks require their existing bindings and display setup as documented in `.github/workflows/qt-delivery.yml`; unavailable prerequisites are evidence gaps, not passing results.
- Definition of done: both structural findings are removed, all listed invariants are demonstrated, focused/full unit and metering toolkit checks pass, and static checks pass without suppressions introduced to bypass the boundary.
- Specification-time limitation: these commands have not been executed for this document; implementation acceptance requires fresh results on the implemented target.

## Assumptions and deferred evidence

- Compatibility assumes repository callers are the supported import consumers; any external user of adapter record imports must be identified before removing temporary aliases.
- No persisted record serialization by Python module path was found in the inspected affected flows; any such external consumer would require a separately agreed compatibility policy.
- Production data and operational migration readiness remain outside this specification; no schema migration is needed for the proposed code-only changes.
