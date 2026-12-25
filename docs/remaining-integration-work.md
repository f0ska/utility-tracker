# Remaining integration work

This is the contributor decision list after reconciling the integration plans
against the tracked implementation. GTK and Qt workflows, household onboarding, meter
episodes and native delivery automation already exist. The items below distinguish
confirmed integration boundaries from product options that have not been accepted.
No production database, external CI result or clean-machine acceptance was inspected.

## Confirmed integration boundaries

### Legacy-to-metering migration preparation

The offline [household migration procedure](household-migration.md) supplies explicit
mapping validation, complete source inventory, immutable historical transfer,
reconciliation and backup/restore rehearsal. Migration runs only on a new isolated
copy; application startup does not transfer facts. See the procedure for synthetic
evidence and the remaining production-specific mapping, baseline and cutover inputs.
Production execution requires separate authorization. Legacy source remains immutable
for one or two successful monthly cycles; later cleanup is a separate operation.

### Delivered household and account integration

Explicit household workspaces now scope services, periods, charges, payments,
reminders, history, reports and Excel in both GTK and Qt. Suppliers and tariff
plans are shared; named service instances, financial accounts and independent
submission-account assignments belong to their household. Month-effective account
changes retain old-account balances and saved ownership. Shared-rate corrections
require a complete explicit preview. Service disable/resume preserves stream
continuity or requires fresh manual openings after a collection gap.

Qt first-run setup publishes an explicitly configured household atomically. GTK
first-run setup publishes an empty catalogue. Both desktops require an active
household selection for accounting. Production mapping, baseline and cutover facts,
rehearsal, execution and any source-data cleanup remain separate.
See the [household contract and evidence matrix](household-integration-spec.md).

## Unaccepted product options

### Service configuration and lifecycle

The five built-in presets cover electricity (day/night), gas, gas distribution,
water and garbage. Generic report formatting already accepts one/two/three-zone
electricity inputs; that does not provide a user-configurable service/zone editor
(`core/service_presets.py`, `presentation/quick_report.py`).

Named repeatable built-in instances and whole-month disable/reactivate are delivered.
Custom component/zone editors, custom presets, area-based charges and new heating
service kinds remain unaccepted. Any extension needs an explicit service contract,
historical compatibility and fixed examples before implementation.

### Report comparison and selected-charge payment

Quick Report emits saved submitted endpoints; billing commands address one
period/service (`presentation/quick_report.py`,
`application/desktop/billing_workflow.py`). Two UX candidates remain: show previous
and current readings together for comparison with supplier replies, and pay selected
charges together.

Before accepting comparison, specify replacement, absent-meter and missing-history
display without bridging episodes. Before accepting bulk payment, specify selected
charge identity, amount allocation and transaction atomicity. Completion evidence is
an accepted UI/command contract with examples for those cases and partial failures.

### Supplier-specific split-tariff rounding

Calendar-day splitting of fixed and quantity components is implemented, with saved
intervals visible in details and Excel (`core/period_workflow.py`, `core/billing.py`).
Unchanged rates do not require extra segments. A split component's exact total is
rounded half up once, and its interval amounts add up to that total. Enter the rate
the supplier bills with, which can be rounded more coarsely than its published
tariff. A separate supplier-specific rounding policy needs actual supplier rules
before a change can be justified. The next deliverable is documented rules and fixed
expected examples for affected suppliers; completion evidence is agreement on those
examples and the financial-history impact.
No new rates or rounding requirements are assumed here.

### Deferred meter operations

Retrospective episode correction/deletion, identity editing/deletion, reset/rollover
policy and independent-stream aggregation remain decisions outside the delivered
[meter contract](meter-replacement-spec.md). Returning a meter already creates a
fresh episode; persistent physical-device/register identity is not required by the
implemented model and is not a prerequisite for future work.

Select a concrete operation and settle immutable-history, revision and quantity
semantics before implementation. Completion evidence is an accepted contract with
examples for closed episodes and saved bills, including rejection cases.

## Release evidence boundary

Explicit entrypoints, production storage, startup locking, desktop installation,
Windows portable ZIP, Linux AppImage, CI checks and artifact/release publication
are implemented. MIT project license creation is complete. Repository inspection
does not establish the latest CI success, clean-machine manual acceptance or final
legal publication review. The next release deliverable is recorded CI/artifact
results, native manual acceptance (including export, clipboard, dialogs and icon)
and completed publication review under the existing
[distribution checklist](qt-distribution.md). No new installer project is implied.

## Current references

- [README](../README.md): runtime, onboarding, storage and installation.
- [Meter accounting contract](meter-replacement-spec.md): delivered behavior,
  deferred boundaries and synthetic verification.
- [Desktop workflow ADR](adr/0001-desktop-workflow-seam.md): UI adapter ownership.
- [Payment ledger ADR](adr/0002-payment-ledger-and-immutable-history.md): immutable
  financial facts and settlement ownership.
- [Domain context](../CONTEXT.md) and [third-party notices](../THIRD_PARTY_NOTICES.md).

Completed Qt bootstrap/parity stages, historical test counts and commit sequences
are no longer future tasks. Their current operational guidance remains in the
references above rather than in a second implementation checklist.

## Remaining-feature persistence audit

The bounded audit covers tracked CONTEXT.md, README.md, docs/*.md, docs/adr/*.md
and Python/SQL TODO/FIXME/NotImplementedError markers. No additional accepted missing
product feature requiring pre-cutover persistence work was identified beyond migration
preparation. Unaccepted options below remain product decisions. Future schema upgrades
and later cleanup can occur without repeating the bounded historical transfer.

| Feature / source | Status | Persistence impact and pre-cutover disposition |
| --- | --- | --- |
| Household scope, repeated named presets, independent account roles, month-effective assignments/activity, old-account settlement, shared plans/copy, outputs and onboarding; docs/household-integration-spec.md:3-6, 138-211 | Delivered | Existing household tables cover accepted features; preservation and continuation checks in M2/M3 |
| Meter install/remove/return, real episodes, absence, dormant resume/shared collection; docs/meter-replacement-spec.md:25-31; docs/household-integration-spec.md:138-164 | Delivered | Existing stream/episode records; explicit migration ownership and opening boundary in M3 |
| Complete historical transfer/reconciliation/backup/cutover; docs/remaining-integration-work.md:11-24 | Delivered migration tooling; production evidence pending | M1–M4 implement preparation; separately reviewed production mapping/rehearsal and execution remain |
| Custom components/zones/presets, heating and area-based charges; docs/remaining-integration-work.md:44-53; CONTEXT.md:8-14 | Unaccepted | Likely future service/preset structure and quantity configuration additions; preserve original catalog definitions and typed snapshots now; no invented custom contract |
| Previous/current report comparison; docs/remaining-integration-work.md:55-62 | Unaccepted | Existing saved endpoints provide input; presentation policy needed, no schema requirement established |
| Bulk selected-charge payment; docs/remaining-integration-work.md:55-62 | Unaccepted | Existing payment facts may suffice; grouping/allocation/atomicity contract remains open, no schema requirement established |
| Supplier-specific rounding; docs/remaining-integration-work.md:64-76 | Unaccepted | May require future versioned policy/snapshots; retain priced lines and raw source now without recalculation |
| Retrospective episode correction/deletion; docs/remaining-integration-work.md:79-89 | Deferred/unaccepted | Likely new correction/audit semantics; preserve real episode IDs and immutable charge provenance, no inferred historical replacements |
| Identity editing/deletion; docs/remaining-integration-work.md:79-89 | Deferred/unaccepted | May require tombstone/audit policy; stable opaque identities prevent forced remapping, no destructive cleanup now |
| Reset/rollover; docs/meter-replacement-spec.md:68,121 | Deferred/unaccepted | Likely explicit event/register semantics; existing readings cannot supply missing reset facts, so do not prepopulate them |
| Independent-stream aggregation; docs/remaining-integration-work.md:79-89 | Deferred/unaccepted | May add component-to-many-stream rules; preserve separate source identities, no automatic aggregation |
| Persistent physical device/register identity; docs/remaining-integration-work.md:81-85 | Not required | Possible additive future model; cannot reconstruct physical identities from historical readings |
| Remove inert charges paid/status/paid_date; docs/adr/0002-payment-ledger-and-immutable-history.md:36-39 | Deferred cleanup | Explicit future SQLite table rebuild remains; compatibility data retained rather than dropped during preparation |
| Remove retained source tables; docs/household-migration.md | Deferred cleanup | Would require later explicit table cleanup authority; source archive keeps transfer independent from cleanup |
| Native release/CI/manual/legal evidence; docs/remaining-integration-work.md:91-100 | Delivered tooling, evidence pending | No accepted database feature/schema change; remains release evidence outside migration |
| UI feedback UI-01 through UI-23; docs/ui-feedback-backlog.md:8-30 | Delivered | No missing persistence feature stated |
| Application dependency remediation; docs/architecture-remediation-spec.md:163-167 | Code-only contract | No data migration required by this architecture work |
