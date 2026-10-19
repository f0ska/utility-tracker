# Monthly meter accounting

## Household workspace integration

The household-wide contract in [household integration](household-integration-spec.md)
extends this meter contract. The legacy adoption/activation APIs and legacy service
keys described below remain supported only in legacy workspace mode. A selected
household uses explicit stable instance IDs, owned component bindings and normal
manual installation or an empty stream for initial absence; it never creates a
legacy activation. New household onboarding may prepare those explicit openings
without creating a financial fact. Workspace choice is explicit and persisted.

Household Services disables after the final active month and resumes at an explicit
first active month. A dormant collection gap requires a fresh episode/openings;
continuously collected shared streams keep their episode. Resume forms project the
exact required opening stream IDs while retaining all snapshots for freshness checks.
Payment and submission account assignments remain independent and month-effective;
changing accounts does not reinstall the meter or move old money. Production mapping,
migration and legacy removal remain deferred. Both native toolkits exercise these
paths in their household conformance modules.


## Status and delivery boundary

Both GTK and Qt expose the shared meter workflow through «Лічильники»: explicit household, supplier and account creation, service-template streams, component bindings, adoption, installation/removal and read-only episode history. Episode-aware monthly saving, prompts, saved details and submission reports are integrated. Verification uses isolated synthetic databases; no production database was inspected or migrated. Production legacy mapping and migration execution remain deferred.

Installation and removal belong to billing months. An integer sequence orders operations within one stream and month; it represents order, not elapsed time. Exact dates, timestamps, removal reasons and verification workflows are not required. Returning a physical meter creates a new accounting episode with fresh opening readings. No persistent physical-device identity or device/register mapping is needed for this increment.

## Current runtime behavior

Services remain on the legacy path until explicit adoption. The integrated runtime preserves these boundaries:

| Domain | Existing implementation and constraint |
| --- | --- |
| Accounts | `utility_services` stores payment `account_key`, separate `reading_account_key` and account-number text (`db_migrations.py`); logical settlement keys are already meaningful. |
| Readings | Unadopted services retain `(period, channel_id)` legacy readings. Adopted services persist episode endpoints and immutable saved calculation provenance. |
| Consumption | Adopted services sum episode-local quantities before the existing tariff calculation. Unadopted services retain the latest-earlier-reading legacy calculation and its existing missing-input behavior. |
| Tariffs | Existing effective-date intervals and calendar-day allocation remain owned by `core/period_workflow.py`; monetary rounding remains in `core/billing.py`. |
| Services | Water supply and wastewater reuse one water channel; electricity has separate day/night channels (`core/service_presets.py`). |
| Financial history | Saved charge lines retain quantities, rates, amounts and tariff intervals; the account ledger owns payments, skips, adjustments and reversals (ADR-0002). |

Household and supplier identities are implemented in the explicit backend and are not inferred from captions or private runtime data. No production database was inspected or migrated for this increment.

## Ownership and identities

A household is a stable property with a name and optional address. A supplier is an independent company identity. A supplier account belongs to one household and supplier, and several services may share it. Services retain distinct payment-account and reading-submission-account roles. Changing a supplier or account must not require reinstalling a meter or reassign historical financial ownership; existing settlement keys and saved financial snapshots must survive integration.

A measurement stream belongs to a household and survives meter replacement. Its channels have stable explicit IDs, semantic roles and units. A service's metered component explicitly binds to a stream/channel quantity in the backend. Water supply and wastewater can reuse one quantity; day and night remain separate channels of one meter record. Equal units do not imply shared identity or authorize aggregation. Parallel measurement belongs to separate streams.

A meter episode is an accounting record for one installation-to-removal interval, with its own initial and final readings. A returned meter is a fresh episode even when the same physical object returns. Removed episodes remain historical inputs. The pure module accepts an opaque household ID and implements no household, supplier or account CRUD.

## Implemented public contract

`calculate_monthly_consumption(stream, episodes, month)` validates the entire supplied history before returning a result. Callers supply all episodes for that stream. Malformed input raises `MeteringError`, a `ValueError` subtype. Public records are frozen dataclasses; collection fields require tuples and readings require `Decimal` values.

| Public record | Fields and meaning |
| --- | --- |
| `MeasurementChannel` | `channel_id`, semantic `role`, `unit`. |
| `MeasurementStream` | `stream_id`, `household_id`, nonempty `channels` tuple. |
| `MeterBoundary` | Calendar `month` in `YYYY-MM` (years 0001–9999), nonnegative integer `sequence`; booleans are rejected. |
| `ChannelValue` | Explicit `channel_id` and finite nonnegative `Decimal` `value`. |
| `MonthlyReading` | `month` and `values` tuple; channels may be omitted to represent incomplete input. |
| `MeterEpisode` | Unique `episode_id`, `stream_id`, `opening`, complete `opening_values`, optional paired `closing`/complete `closing_values`, and monthly `readings`. |
| `MonthlyConsumption` | `month`, `stream_id`, `channels`, `missing_endpoints`, and `active_episode_id` at month end or `None`. |
| `ChannelConsumption` | `channel_id`, `known_subtotal` from complete episode-local differences, and complete `quantity` or `None`. |
| `MissingEndpoint` | `episode_id`, `channel_id`, required `month`, and `kind` (`previous_month` or `current_month`). |

Opening and closing endpoints contain exactly one value for every stream channel. Duplicate or empty identities, duplicate channel values or reading months, unknown channels, incompatible stream IDs, invalid months/sequences, mutable collection inputs, non-Decimal readings, NaN, infinity, negative values and decreasing readings are rejected. Supplied values are checked chronologically per episode/channel, including opening and closing values; no clamping, reset or rollover interpretation occurs.

Boundaries sort by month and sequence. All boundary positions in a stream are unique; opening is strictly before closing. Episodes cannot overlap, and an open-ended episode must be last. Tuple order has no semantic effect. Gaps are allowed and infer no consumption. A monthly reading represents the episode's month-end endpoint: it is allowed from its opening month while active at month end, but never in its closing month or outside its lifetime. Closing values are authoritative for removal months.

The module owns no mutations, clock or sequence allocation. The SQLite storage adapter allocates sequences and persists install/remove operations.

## Monthly quantities and missing values

For each episode intersecting the requested month and each channel:

1. Use its opening value if installed that month; otherwise require exactly the immediately preceding calendar month's reading from that episode.
2. Use its closing value if removed that month; otherwise require the requested month's reading from that episode.
3. Add end minus start only when both values exist. Never subtract values belonging to different episodes or substitute an older baseline.
4. Report each missing endpoint, omit that incomplete difference from `known_subtotal`, and set only that channel's complete `quantity` to `None`.

A known complete `Decimal("0")` is measured zero. A missing quantity is incomplete input. No episode intersecting a month yields complete zero measured quantities without requesting readings; this makes no assertion about unmetered household usage. `active_episode_id=None` independently means there is no active episode at month end. A removed episode still contributes in its removal month even when no meter remains active.

Only missing current endpoints of an active meter are current-reading prompts. Missing historical baselines remain separately identifiable for later UI handling. When no meter is active at the selected month end, both native period forms omit current reading fields and explain that provider amounts and payments remain available. Users enter provider bill amounts and pay through existing financial ownership during periods without a meter. No dated-gap attribution, inferred unmetered quantity or provider-assessment subsystem is required.

## Worked scenarios

| Scenario | Expected result |
| --- | --- |
| Same-month old → temporary → returned | Old opens 1000 and closes 1012; temporary opens 50 and closes 57; returned opens 1015 and ends month at 1023: `(1012−1000)+(57−50)+(1023−1015)=27`. Three episodes; return never uses 1012 as its baseline. |
| Multiple same-month replacements | Close old at sequence 1, open temporary at 2, close it at 3, open returned at 4; reversed input tuple order gives the same result. |
| Continuous episode | June opening 10, June month-end 15, July month-end 15, August month-end 19 gives 5, 0, 4. Month boundaries do not reinstall the meter. |
| Missing preceding month | June reading 15, missing July, August reading 19 makes August incomplete; do not report 4 as August usage. |
| Removal without replacement | Opening 1000 and closing 1012 in June gives June quantity 12 and no active meter; July needs no reading and has zero measured quantity. |
| Return after several months | Keep a temporary episode continuous until its removal month; create a fresh returned episode with its own new opening values. No return duration is assumed. |
| Partial day/night input | Closed episode contributes day 10/night 4; new episode contributes day 3 but lacks night endpoint: day quantity 13, night known subtotal 4, night quantity `None`. |

## Delivered tariff seam

`calculate_utility_period(period, definition, period_input, previous_readings=(), *, metered_quantities=None)` accepts an explicit immutable tuple of `NamedValue` entries keyed by metered tariff component. The tuple must cover exactly all METERED components, with finite nonnegative Decimal values; duplicate, missing, unknown and invalid values reject with `PeriodCalculationError`. Nonempty current or previous readings are ambiguous and reject, even when their values are None. Validation precedes the billed-only return. Omitting the argument preserves legacy behavior; ordinary QUANTITY inputs remain independent.

`SQLiteMetering.calculate_service_period(household_id, month, period_input)` explicitly previews pricing in one read transaction. It resolves persistent component IDs against the active catalog, revalidates household/account/channel/unit ownership and complete bindings, and loads each distinct bound stream once. Components sharing a legacy channel must share one explicit measurement source. Each tariff component is priced once; fixed charges are independent of episode count. Unbound incomplete channels do not prevent complete bound quantities from being priced. Removed episodes retain their monthly contribution; a complete zero remains valid.

`IncompleteMeterQuantitiesError`, a `PeriodCalculationError` subtype, exposes immutable `consumptions` with original missing-endpoint diagnostics. No partial subtotal or legacy fallback is returned. Provider-entered billed amounts and payment persistence remain available through existing independent operations.

The frozen `MeteredServiceCalculation` contains `household_id`, `month`, `definition`, `period_input`, `binding`, `streams`, `consumptions`, `metered_quantities` and `calculation`. Streams and consumptions are ordered by stream ID; quantities follow catalog component order. This is an in-memory preview with exact stream revision/history and current catalog/input/binding provenance, not a persisted historical bill or an effective historical financial-ownership assertion. Billed-only calculations return None.

Replacement boundaries do not become tariff effective dates. `_rate_intervals`, `_split_component`, `calculate_bill`, allocation and rounding are unchanged. No synthetic reading snapshots, charge rows, payments or settlement IDs are produced. Construction and pricing neither initialize tables nor migrate data; this preview remains separate from the atomic desktop period-save path described below.

## Remaining migration boundary

Storage, opt-in pricing and both native desktop integrations described here are
implemented. The remaining preparation and deferred product decisions are tracked
in [remaining integration work](remaining-integration-work.md). Production legacy
migration requires reviewed mapping, synthetic fixtures, backups and restore
rehearsal before any separately authorized execution.

Migration must preserve existing charge/payment snapshots, ledger facts and settlement keys without recalculation. Existing monthly readings cannot establish historical episode openings or replacement events: do not invent them from unavailable evidence. Review legacy-to-stream mapping and an explicit opening/cutover boundary before adopting episode accounting. Unadopted services keep their existing runtime authority; adoption uses explicit confirmed or manual opening values and never reconstructs historical replacements.

Reset/rollover policy, retrospective replacement corrections, independent-stream aggregation and production-data migration execution are outside this increment.

## Verification

The focused command is `.venv/bin/python -m unittest tests.test_period_workflow tests.test_metering tests.test_metering_storage tests.test_metering_pricing -v`. Tests exercise the public calculation interface, the 27-unit example, deterministic ordering, continuous months, missing endpoints, zero/absent distinctions, removed-meter contributions, explicit multichannel bindings and malformed history rejection. Repository regression gates remain unittest discovery, GTK conformance, basedpyright and ruff as recorded in the accepted implementation plan.

## Explicit SQLite backend

Initialize the existing normalized database first, then explicitly call
`SQLiteMetering(connection_factory).initialize()` from
`adapters.sqlite_metering`. The default factory is `db.get_connection`;
tests inject `db.connection_factory(path)`. Initialization is restart-safe and
adds only `metering_*` tables with an independent version marker. Both desktop builders initialize the additive schema at startup. Initialization
creates no household, stream, activation, reading or financial facts; users adopt
services explicitly.

The adapter exports frozen `Household`, `Supplier`, `SupplierAccount`,
`ComponentBinding`, `ServiceBinding`, and `StreamSnapshot` records.
Identity creation and stream creation are insert-only. Supplier accounts belong
to a household and supplier; service bindings independently select nullable
payment and submission accounts. Binding replacement requires the complete
expected prior binding. Components explicitly select a stream/channel owned by
the same household. Multiple components may reuse one quantity, including water
supply and drainage; day and night select separate channels. Measurement units
come from the component's referenced legacy measurement channel, which must
belong to the same service and match the new channel exactly. Component tariff
units do not substitute for measurement units.

`install`, `remove`, and `save_monthly_reading` require the caller's
`expected_revision`; each successful command increments it once. Stale commands
and replays raise `MeteringConflictError`; callers reload before retrying.
`load_stream` returns an immutable snapshot of the complete history and revision;
`calculate_monthly_consumption(stream_id, month)` calculates from one consistent
stored snapshot. Values round-trip as Decimal text without float conversion.
Each write uses one transaction and rolls back all rows and the revision on
failure. Removal can supersede a same-month monthly reading only with final
values at least as large as saved values. Persisted opening and closing boundaries
and their values are immutable. Monthly readings may be replaced under complete-history
validation and revision checks, including readings before a closed episode's
closing month.

This backend leaves existing financial snapshots, settlement keys and billing
consumers unchanged. Historical financial ownership remains with existing settlement keys and saved
snapshots. Activated catalog measurement sources are protected; period saves retain
explicit quantities and provenance. Production legacy mapping and migration execution
remain deferred. Configured foreign
keys may reject legacy deletion of referenced catalog entries.


## Automatic-month preparation

`DesktopMeteringWorkflow(storage, clock)` now provides shared read-only
`prepare_adoption(household_id, stream_id, meter_present)`,
`prepare_operation(household_id, stream_id, action)` and
`validate_preparation(form, values, baseline_confirmed=False)` entry points.
The injected trusted clock is sampled once inside each adapter read transaction.
Forms contain immutable facts, the derived current or preceding month, a warning
when applicable, all declared endpoint fields and exact prior-month baseline
suggestions. Available suggestions require explicit confirmation; missing values
require manual entry. Adoption without a meter accepts no opening values.

A saved preceding period always selects the current month. Otherwise, saved
readings (including zero and incomplete channel sets) close eligibility when a
meter is present; without a meter, effective positive settlement-account payments
close it. Bill amounts and compatibility paid columns do not establish payment.
Shared source bindings use one context. No user-selectable operation month exists.

Validation reloads the entire context in one consistent transaction and rejects
any relevant change, including clock rollover, even if the resulting month would
stay equal. Invalid, missing or unknown endpoints and decreasing removal values
are rejected without writes. A validated preparation carries parsed Decimal
values; it is not a write authorization token. A later commit must reload and
compare the context under its own write transaction.

Both desktop builders inject the trusted clock into this preparation owner. GTK
and Qt display its fixed month, warning and candidate source month and submit the
complete retained preparation to the atomic commit path. Preparing a form alone
changes no financial or reading snapshots.
The focused preparation check is `.venv/bin/python -m unittest
tests.test_desktop_metering_workflow tests.test_metering_storage
tests.test_metering_pricing -v`; all databases in these checks are synthetic.

## Backend activation and saved monthly facts

The opt-in backend boundary is now `DesktopMeteringWorkflow.commit_preparation`.
Callers first obtain `prepare_adoption` or `prepare_operation`, retain that complete
immutable form, and submit all returned channel fields. Commit rechecks the form
under the same SQLite write transaction that creates activation or transitions.
Each channel whose supplied value equals its exact prior-month candidate requires
explicit confirmation, including when other channels are entered manually. The
activation source is `confirmed_legacy` when every opening value reuses a candidate,
`mixed_confirmed_legacy` when only some do, and `manual` when none do, regardless of
whether confirmation was supplied. Adoption without a meter records `absent` and persists activation
without creating a synthetic episode. Legacy service/channel ownership is exclusive
and the adopted measurement bindings remain pinned.

`SQLiteMetering.initialize` explicitly upgrades metering schema v1 to v2 without
adopting services or rewriting existing charges. Activated streams reject the
standalone install/remove/monthly-reading methods. Operation-month selection still
comes from the trusted clock and submitted-period/payment facts; replay, stale
forms and month rollover conflict before any commit.

The shared period editor and desktop form carry `expected_metering_context` through
`PeriodForm.submission` into `SQLiteNormalizedPeriodWorkflow.save`. Callers must
return the displayed context unchanged. Activated period saves require every
applicable stream's complete month-end endpoint, while absent streams require no
endpoint and retain removed-episode consumption. All endpoints, revisions, ordinary
quantities, calculated charge lines and versioned provenance commit together.
Legacy channel keys remain input aliases; saved provenance retains the actual
stream, episode and channel identities. Activated endpoints never enter legacy
`meter_readings`.

Tariff correction dispatches on each charge's saved provenance. Episode charges
use saved explicit quantities and saved ordinary quantity inputs, even after later
meter replacement. Legacy charges retain the legacy correction path. Unknown or
malformed episode provenance rejects correction. Historical details expose typed
`episode_provenance`; submission reports contain only real submitted month-end
endpoints, with no synthetic cross-device cumulative reading. Absent meters produce
no reading fields or missing-reading reminders.

Persistent ordinary-SQL guards reject old-writer attempts to change activated
legacy inputs, calculated amounts, quantities or charge lines. Authorized period
save/correction owns exact transaction-local rows in `metering_write_scope`, removes
them before commit, and rolls the whole transaction back on failure. SQLite writer
serialization prevents another connection from borrowing uncommitted scope.
Provider billed amounts and account-ledger payments retain their existing paths.
These guards protect against accidental older writers; older readers do not gain
episode-aware presentation. Both native widgets consume these episode-aware projections.


## Native management and verification

Open «Лічильники», create/select an оселя, optionally create a постачальник and
особовий рахунок, then create a stream from the service template and explicitly
bind every metered component. Water supply and drainage select the same source;
electricity retains separate day/night fields. Payment and submission roles are
independent and can be unset. After adoption, source bindings are pinned while
account-role changes remain available without reinstalling a meter. These roles
configure metering only: existing payment/report account settings remain in
«Рахунки» and saved financial ownership never moves silently.

Explicit adoption asks whether a meter is present. Candidate opening values begin
unconfirmed; missing values require manual entry. Installation/removal capture all
channel endpoints and show the automatically selected current or eligible preceding
month without a month picker. A returned meter starts a new episode. History shows
opening/closing months and all endpoints, including removed episodes. Identity
editing/deletion and retrospective episode corrections/deletion are deferred.

Validation preserves entered values and offers a retry. A conflicting binding,
preparation or period context preserves values for inspection and disables stale
submission; close and reopen to load fresh facts. Successful mutations refresh the
meter screen and relevant existing destinations without changing open forms.

Focused shared integration checks:
`.venv/bin/python -m unittest tests.test_metering_desktop_integration tests.test_metering_activation tests.test_desktop_metering_workflow -q`.
Native lifecycle checks:
`xvfb-run -a .venv/bin/python -m unittest tests.gtk_metering_conformance -q` and
`QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests.qt_metering_conformance -q`.
Both exercise real creation/selection/click controls, confirmed/manual/mixed/absent
adoption, same-month replacement and a real period submission yielding 27, removed
month quantity 12, later absence, provider bill/payment controls, stale forms and
rendered saved details/report endpoints after restart. Synthetic checks do not
certify production migration. GTK requires a working native display environment.
