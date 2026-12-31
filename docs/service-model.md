# Household service model

Providers, catalogue services and tariff plans are shared global identities. A
household owns subscriptions to catalogue services. Each subscription has its
own identity, title, ordering and revision; its identity survives provider,
account, tariff and billing-method changes. Selecting a different catalogue
service creates a new subscription. Names do not define identity or uniqueness.
A catalogue service is the actual selectable service, not a service type.

## Relationships

A catalogue service may be available from many providers, and a provider may
offer many catalogue services. An explicit provider-service membership records
each availability relationship. A household has many subscriptions and financial
accounts. Each subscription has dated assignments and activity intervals. An assignment identifies the household and
service, effective month, provider, account, billing method, optional tariff
plan, optional submission supplier account and revision. The provider is an
existing supplier. The financial account links to a provider personal account;
several services may share an account when its household and provider agree.
A plan belongs to both a provider and a catalogue service and can be reused by
compatible subscriptions across households. A plan for another catalogue
service is rejected even when its units match. Each new assignment requires an
active provider-service membership, including monthly-amount assignments.
An archived catalogue service or an inactive membership cannot be newly selected;
existing reads and historical snapshots stay valid. Neither desktop archives a
service or deactivates a membership.

For example, two apartments can select the same electricity provider, catalogue
service and one-zone tariff while retaining separate subscriptions, accounts and
meters. Changing one apartment’s subscription does not change the other. Other
tariff variants, such as two-zone or business rates, are separately named plans.

A household also owns physical meters. A meter has a display name, immutable
registers and units, and episodes; it belongs to neither a provider nor a service
type. A dated measurement binding explicitly maps a metered component role to
one source or a sum of same-unit sources in the household. Equal units alone do
not select a source. A stream may serve more than one service.

## Billing methods

- **Metered:** a tariff plan is required, with at least one metered component.
  It may also contain fixed components.
- **Fixed:** a tariff plan is required and every component is fixed. Its
  scheduled rate is the recurring monetary amount, not a quantity multiplier.
- **Monthly amount:** no plan or measurement bindings are used. The provider
  amount is entered for each period, must be a finite nonnegative decimal, and
  may be zero. It is the obligation; no amount carries forward. There is no
  calculated amount, invented rate or calculation line.

Metered and fixed charges use the existing period calculation. Monthly amounts
are saved as billed-only charges, with calculation marked not applicable. The
amount belongs to the period charge, not reusable configuration. New household
configuration does not require an entered consumption quantity.

`legacy_quantity` is a read/import-only compatibility state. Existing saved
quantity charges remain readable with their original snapshots. New setup,
change, quantity-default edits and unsaved period calculation reject quantity
plans until an explicit dated fixed or monthly-amount assignment replaces them.
Migration does not infer a recurring amount from a rate, area, occupants,
defaults or an earlier bill.

## Rate changes within a month

A new rate applies from its effective date (`YYYY-MM-DD`) inclusive. Editing a
component at an existing date replaces that rate. A different date adds a new
entry to the schedule. Quantities and fixed fees are split by
calendar days, and a month with one rate has no extra lines. The exact total of a
component is rounded half up once, and the amounts of its lines add up to that total.
Enter the rate the provider bills with, which can be rounded more coarsely than its
published tariff.

## Dated changes and history

Provider, account, plan and method changes take effect at an explicit month.
Preparation captures the relevant revisions, saved periods, later boundaries
and source consumers; commit rechecks the state transactionally and rejects
stale changes or changes affecting saved months. A later explicit assignment
retains its own configuration. An unchanged request does not churn revisions.
The meter sources of a preset service are fixed after its first saved charge. A
catalogue service can change them by month if saved months keep their meaning.

A provider switch preserves the service identity and all old charges and
ledger facts. Later charges use the new account; debt or credit on the old
account remains there and is separately payable, with no implicit transfer.
A switch away from metering ends this service's source consumption, while a
shared stream continues collecting for other consumers. A switch to metering
requires complete explicit compatible bindings and any episode openings required
by the meter lifecycle.

New provenance freezes catalogue and subscription identities and titles, method,
provider, optional plan, roles, bindings and stream snapshots. Historical payloads remain decodable
without re-encoding; history uses frozen charge and provenance data rather than
live catalogue labels. Migration and provider switches never invoke the
[tariff correction](household-integration-spec.md#tariff-corrections).

## End of service availability

A provider can stop operating or stop offering one service. This is separate from ending
the service of one household.

### Provider cutoffs

- A cutoff applies to a provider or to one of its services. Its month is the first month
  without the service: a January cutoff still allows the December readings and bill.
- «Послуги й тарифи» shows the affected households before confirmation. A cutoff
  cannot affect a saved charge and cannot be created again for the same target.
- From the cutoff month, services of that provider receive no new readings or charges.
  Saved readings and charges remain, and issued bills can still be paid.
- A physical meter stays available to other services and to a later provider.

### Household follow-up

- The dashboard of every affected household names the service, the provider and the
  cutoff month. The notice also appears before the first saved month.
- «Змінити постачальника» and «Припинити послугу» open the form for that household and
  service with the earliest month that can still be changed. If that month differs from the
  cutoff, the notice shows both. If no month is available, the notice says so.
- Each change is confirmed for one household. Nothing changes for other households.

### Final readings

- The app offers the readings form of an unsaved final month from «Лічильники» and from a
  refused archiving. It becomes available after that calendar month ends and stays
  available when a replacement service is already active after a gap.
- Final readings, the installation of the meter for the replacement service and archiving
  are separate actions. Enter the final readings first.

### Removal

Providers, catalogue services and tariffs cannot be deleted.

## Ownership and compatibility

Household configuration owns the shared catalogue, provider-service
memberships and tariffs, as well as subscriptions, assignments, activity and
bindings. Household metering owns physical episodes and readings; configuration
may request close or resume operations within its transaction. Period storage
owns saved charges and provenance. The ledger owns payments, skips, adjustments
and reversals. Core defines domain records and rules, application contracts and
workflows use them, adapters implement persistence, and composition constructs
the SQLite-backed objects.

Legacy service types, offerings and plans remain compatibility data for existing
databases and historical import. Missing or ambiguous catalogue mappings require
configuration; catalogue labels and archive flags do not govern canonical service
or meter validity. Presets may seed explicit
plans without permanently owning a service. The normalized catalogue remains readable by offline history migration.

## Isolated-copy regeneration

Household and utility configuration targets use schema version 2. Normal
initialization rejects incompatible version 1 targets with a regeneration
requirement. The offline migration CLI offers `--rebuild-household-target` for
an isolated destination copy: path validation, backup and writer lock precede
rebuild, and the source is never opened for writes. This is not an operation on
the user's production database.

Rebuild accepts only the recognized old target schema and known derived table
and guard families. Unknown schema or guards abort before mutation. It removes
only known derived output and source-freeze triggers, in dependency order and
within one transaction, then initializes version 2 and checks source equality
and foreign keys before commit. Failure rolls back the rebuild. Original
normalized and metering source rows, including physical streams and episodes,
remain intact. A fresh preview and manifest select retained streams as existing;
a stale manifest requesting a colliding new stream is rejected.

Imported historical charges preserve source amounts, lines, quantities,
provenance and financial meaning without recalculation. Provider ownership is
imported only from authoritative matching plan and personal-account ownership;
unknown or conflicting ownership remains a compatibility issue until an
explicit valid assignment resolves it. Source payments, skips, adjustments and
reversals remain unchanged.

## Migration manifest version 3

The migration file explicitly declares provider IDs and names, supplier personal
account IDs with household, provider and account number, catalogue service IDs
and titles, provider-service pairs, and tariff IDs with provider, catalogue
service, name and source component mappings. Each source service mapping names
its household subscription, catalogue service, provider and historical plan,
as well as its explicit cutover method and plan. Stream mappings supply display
name, channels, existing/new mode and meter lifecycle and baseline evidence.
The file supplies identities and ownership relationships that source data cannot
establish; migration never guesses them from names, account text or presets.

Migration creates or explicitly reuses the declared suppliers, personal
accounts, catalogue services, availability relationships, tariffs, household
subscriptions and meters, and imports frozen charges and ledger facts
atomically. Existing IDs are reused only when their authoritative fields and
structures match; equal names do not merge identities. Shared tariffs require
matching component kinds, units, roles and full dated rate schedules after
component mapping. Distinct source services may reference one shared tariff,
while each source service maps exactly once to its household subscription.
Mappings, ownership, collisions, tariff equivalence and meter evidence are
validated before target writes. Existing physical streams are selected with
`mode=existing`, preserving their readings and lifecycle evidence.

Historical quantity plans remain evidence; a future fixed amount schedule or
monthly-amount cutover must be supplied separately. Older manifest versions
remain historical compatibility input or require an actionable version 3
mapping; they do not supply the declarations needed for complete new-model
migration. A real migration requires the user's actual mappings and meter
confirmations.
