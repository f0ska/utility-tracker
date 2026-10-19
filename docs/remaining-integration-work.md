# Remaining integration work

This is the contributor decision list after reconciling the integration plans
against the tracked implementation. GTK and Qt workflows, household onboarding, meter
episodes and native delivery automation already exist. The items below distinguish
confirmed integration boundaries from product options that have not been accepted.
No production database, external CI result or clean-machine acceptance was inspected.

## Confirmed integration boundaries

### Legacy-to-metering migration preparation

Explicit adoption, replacement, episode-aware monthly saves and saved projections
are implemented; unadopted services retain legacy runtime authority. A production
migration procedure and its reviewed data mapping remain to be prepared.

The next deliverable is an explicit service/channel/account mapping and a reviewed
opening/cutover boundary with known opening facts. Existing monthly readings cannot
establish historical episode openings or replacements; unavailable history must not
be invented. Build synthetic fixtures, rehearse backup and restore, and assert
preservation of saved charge/payment snapshots, ledger facts and settlement keys
without recalculation. Completion evidence is a reviewed mapping and repeatable
synthetic migration/restore results with those assertions. Production execution
requires separate authorization. See the [meter contract](meter-replacement-spec.md).

### Delivered household and account integration

Explicit household workspaces now scope services, periods, charges, payments,
reminders, history, reports and Excel in both GTK and Qt. Suppliers and tariff
plans are shared; named service instances, financial accounts and independent
submission-account assignments belong to their household. Month-effective account
changes retain old-account balances and saved ownership. Shared-rate corrections
require a complete explicit preview. Service disable/resume preserves stream
continuity or requires fresh manual openings after a collection gap.

New onboarding publishes an explicitly configured household workspace atomically.
Existing legacy workspaces remain legacy until explicitly switched; creating or
selecting an empty household performs no migration. Production mapping, opening/
cutover facts, rehearsal, execution and eventual legacy removal remain separate.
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
`application/desktop_billing_workflow.py`). Two UX candidates remain: show previous
and current readings together for comparison with supplier replies, and pay selected
charges together.

Before accepting comparison, specify replacement, absent-meter and missing-history
display without bridging episodes. Before accepting bulk payment, specify selected
charge identity, amount allocation and transaction atomicity. Completion evidence is
an accepted UI/command contract with examples for those cases and partial failures.

### Supplier-specific split-tariff rounding

Calendar-day splitting of fixed and quantity components is implemented, with saved
intervals visible in details and Excel (`core/period_workflow.py`, `core/billing.py`).
Unchanged rates do not require extra segments. A separate supplier-specific rounding
policy needs actual supplier rules before a change can be justified. The next
deliverable is documented rules and fixed expected examples for affected suppliers;
completion evidence is agreement on those examples and the financial-history impact.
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
