# Household accounting

This document owns the rules for household data: identity and storage, the
selected workspace, periods and readings, payments, tariff corrections and
outputs. See [household coverage](verification/household-coverage.md) for
the checks on desktop commands, native output and runtime files.

Related rules live elsewhere:

- [service model](service-model.md): catalogue, subscriptions, billing methods and
  dated configuration;
- [meter accounting](meter-replacement-spec.md): meter episodes, quantities,
  installation, removal and collection gaps;
- [end of service availability](service-model.md#end-of-service-availability): provider cutoffs;
- [ADR-0002](adr/0002-payment-ledger-and-immutable-history.md): ledger and history;
- [household migration](household-migration.md): transfer from the previous accounting.

## Identity and ownership

- Providers, catalogue services and tariffs are shared by all households. Services,
  accounts, meters, periods, charges and ledger facts belong to one household.
- Every household-owned record carries `household_id`, and every child join includes
  it even when its own ID is unique.
- Identities are generated opaque strings. A display name, account number, preset
  key, month or provider name never establishes identity.
- `service_id` identifies a household service. The preset key only classifies it for
  formatting. Component and input keys include the service, so services of one
  preset cannot overwrite each other.
- A financial account may exist without a provider account. No company, number or
  opening balance is invented for it. A provider account has at most one financial
  account in its household, and several services of the household may share it.
- A plan and a payment account from different known providers are rejected.
- The submission account is independent of the payment account. When it is not set,
  the app shows that it is absent and does not substitute the payment account.
- Household commands never write the tables of the previous accounting.

## Storage

- Household tables use the prefix `household_`, shared catalogue tables `utility_`.
  Initialization is additive and safe to repeat. It creates structures only, never
  assignments, balances, readings or payments.
- Measurements and money are stored separately. Episodes own readings, charges own
  a snapshot of the calculation, and the ledger owns payments and reversals.
- Saved charges change only through the [reading correction](#periods-and-readings),
  the [tariff correction](#tariff-corrections) and the entry of a provider amount.
  Their account, assignment and plan identity never changes.
- Triggers keep payments, adjustments, skips and reversals append-only.
- A command rechecks the retained state inside one `BEGIN IMMEDIATE` transaction.
  A failure rolls back all its writes.
- Rows of `household_write_scope` authorize writes to saved charge data for one
  purpose and an exact set of `(household_id, month, service_id)` identities:

  | Data | Insert | Update | Delete |
  | --- | --- | --- | --- |
  | Charge | `period_save` | calculated value: `correction`; identity: never | never |
  | Charge line | `period_save`, `correction` | `correction`, same charge | `correction` |
  | Ordinary input | `period_save` | never | never |
  | Provenance | `period_save` | `correction`, same charge | never |

  The helper in `adapters/sqlite_households/saved_state.py` opens a scope inside the
  caller's write transaction and removes it before commit. Scopes do not nest, and
  initialization rejects a database with a stored scope. The guard protects against
  accidental writers. It is not a security boundary.

## Selected workspace

- A desktop restores the saved household if it is active. Otherwise it opens without
  accounting access and asks for a selection. It never picks the first household or
  one with a matching name.
- `HouseholdContext` is immutable. Every form, action, export and confirmation keeps
  the context it was opened with, plus the revisions it depends on.
- A new selection makes earlier forms, actions and confirmations stale, clears the
  details origin and refreshes every page. The selection generation is valid only
  within the running process.
- The workflow checks the context before dispatch, and the adapter checks ownership
  and revisions again in its transaction. A callback never looks up the household
  selected at the moment of the click.
- A rejected stale command keeps the entered values and writes nothing.
- An archived household is read-only. Archiving is refused while a service is active
  or scheduled, or a final reading is pending. A household can be deleted only when no
  dependent data exists, after confirmation.

## Periods and readings

- The opening date for a reporting month is the first day of the following month
  in Kyiv plus a signed whole-day offset. An active service uses the company on
  its effective reading submission account, or the service provider when no
  separate submission account is configured. It uses that company's override
  when set, including explicit zero, and otherwise inherits the database-wide
  offset, which defaults to zero.
- The earliest service opening date opens the household month. A household month
  with no active services uses the database-wide offset. A later opening closes
  prior months permanently. The latest opening is retained across restart and
  schedule changes, even when no readings or charges have been saved.
- Ordinary entry and correction are limited to the open month, to fields whose
  opening dates have arrived, and to existing reading and lifecycle eligibility.
  A shared meter uses the earliest opening date among the active services that
  consume it. An offset change can affect field availability within the open
  month. Closed ordinary forms are read-only.
- A save merges supplied readings and amounts, including zero, with saved values.
  A shared source is entered once and its channels can be submitted separately.
  The transaction charges each newly ready service once, using all its required
  sources, channels and monthly amounts. If a rate is missing for part of the
  billing interval, automatic calculation waits for that service. Other ready
  services and valid readings can still be saved. Empty months without active services
  and services eligible for a save without fields can still be saved.
- The dashboard shows progress for the open month, including before the first
  charge, and prompts only for actionable missing inputs. Completion reflects
  whether the required inputs are present. Opening and closure follow the
  schedule independently of completion.
- The form asks for target-month readings. A closed incomplete service retains
  its saved readings without a charge. Its next complete calculation uses the
  prior applicable billing baseline for that service, including when another
  service already used a shared reading. Details shows the baseline used.
- Legacy quantity plans require a supported billing method for ordinary entry.
- Dated final readings can coexist with partial ordinary entry. Other services can
  use ordinary entry subject to the open-month and field rules.
- A correction updates only the calculations of that month. It is refused when any
  charge that uses the reading:
  - has a provider amount, including zero;
  - has an active nonzero payment;
  - belongs to an account with an active nonzero account-wide payment effective in
    that month;
  - is a later saved charge.
- A calculated amount, credit, adjustment, skip or reversed payment does not block a
  correction.
- Provider bill updates and account operations follow their own eligibility rules.

## Activity and assignments

- A service resolves to its latest assignment and activity not later than the month.
  Changes start with a calendar month. Dated final readings, resource stops and
  provider switches use an exact date.
- A change that would alter a saved charge is refused. A repeated request without
  changes writes nothing.
- An inactive service gets no charges, reading prompts or new obligations. Debts on
  its accounts remain payable. Its last assignment is kept for resumption.
- Resumption and any required opening readings are saved together.

Examples:

- Water is disabled in June: June stays active and needs final readings. July is the
  first inactive month.
- Water resumes in October after inactive July to September: October needs complete
  opening readings and starts a new episode, even if the value equals the June one.
- Water resumes in July right after June: no month was inactive, so the episode
  continues.
- Another active service uses the same source: collection is continuous throughout.
- The payment account changes from A to B in August: the July charge and its credit
  stay on A, August uses B, and A remains payable.

### Dated end and provider switch

- Dated final readings close one interval independently of ordinary entry. If a saved
  charge already used a month-end reading, closure before that month-end is refused.
- Stopping a resource closes every service that uses the stopped measurement. Debts
  stay on their accounts.
- A provider switch within a month creates a successor agreement on the same meter.
  Both agreements must be metered and use the same sources. The old tariff applies
  through the day before the switch, the new one from the switch date.
- One handoff reading ends the old interval and starts the new one. Each quantity is
  split only across rates inside its own interval, and fixed fees use shares of
  calendar days. Other services on the meter keep their own month-end readings.
- A future switch can be scheduled. Its handoff is entered on or after the switch
  date, before readings that depend on it.
- The two charges keep separate identities and frozen payment accounts. Services
  shows the supply once.
- History only shows what was charged and paid. An older month is not paid separately:
  a payment belongs to the account, whose whole debt the dashboard and the account page
  show.

## Payments and accounts

- The ledger alone writes payments, skips, adjustments and reversals. Money is
  allocated to the oldest charge first, with charges of one account grouped by month.
- Commands on a charge resolve its frozen account inside the transaction. An
  account-wide payment works for any household account, including one without a
  current service.
- Credit stays on its account. Nothing transfers it to another account.
- A skip hides an obligation without creating money. A skipped charge cannot be paid,
  and a paid one cannot be skipped.
- A fact is reversed in full, once, within the same household and account.
- After service on an account is closed, a new payment on it must use the current Kyiv
  date and a payment month after the closed interval. This also holds after the
  service resumes. Earlier payments keep their dates.

## Tariff corrections

- New rates of a shared tariff apply to every household that uses it. The preview
  lists all affected services and every saved charge that would change.
- The user can save the rates only, or also correct all listed charges. There is no
  partial selection. To change one household only, copy the tariff first. A copy has
  no assignments or financial facts.
- Charges qualify for correction only in the previous calendar month while that
  month is open for the affected household, whatever their payment state. Monthly
  amounts, legacy quantity charges and archived households are excluded.
- The confirmation is single use and bound to the context, month, plan and complete
  list of affected charges. Any change of these is a conflict without partial writes.
- A correction uses the saved quantities and frozen identities. It changes calculated
  amounts, lines and the correction record only.

## Error messages of financial commands

- `HouseholdConflictError` and `PeriodCalculationError` become `ConflictError`, and
  other `HouseholdError` become `ValidationError`, with the original exception chained.
  A `DesktopWorkflowError` passes unchanged. Other exceptions are not translated.
- A refusal the user can cause keeps its reason (`USER_FINANCIAL_REFUSALS` in
  `application/desktop/billing_workflow.py`), which `presentation.command_errors` words
  in Ukrainian. Every other refusal gets one general text without internal data.
- Field keys: `payment.custom_amount`, `billed.amount`, `balance_adjustment.period`,
  `balance_adjustment.amount`, `balance_adjustment.reason`,
  `payment_cancellation.reason`, `balance_adjustment.cancellation_reason`.
- Reasons are stripped before submission. A rejection keeps the financial facts and
  the entered values, and neither closes the form nor refreshes the pages.

## Saved readings and outputs

- History, Details, quick report and Excel show only the selected household. They use
  frozen names, accounts, tariffs and readings, also after later configuration changes.
- Readings are resolved through the saved plan and bindings. Components that share a
  source share one reading. Different roles on different sources stay separate.
- A missing endpoint is shown as missing. No other channel or value replaces it.
- A shared account's balance and payments are counted once in household totals and in
  the workbook.
- The quick report has one card for each service and uses the submission account and
  readings saved for that month.

## First run

- An ordinary launch publishes an empty catalogue, then the dashboard offers to create a
  household.
- The first run creates no period, charge, payment or opening balance, and imports no data
  from the previous accounting.
- Publication uses a private staging file, never replaces an existing file and holds
  the writer lock. A failed first run leaves no database.

## Business records of the desktops

Business records are written on the explicit actions below. Preparing an ordinary
reading form or observing dashboard progress can also advance the household's
retained reporting month. That observation persists only opening metadata.

| Entity | Explicit write trigger | Persistence boundary |
| --- | --- | --- |
| Household | Save the new household from the shell or management. Archive, restore and delete use their management actions. | `presentation/navigation.py`, `presentation/households/management.py`, `adapters/sqlite_households/workspace.py` |
| Provider, membership and catalogue service | Save the catalogue service to persist the service, drafted new providers and memberships in one transaction. Standalone provider creation and renaming have their own saves. Confirm a cutoff after preview. | `presentation/catalogue/services.py`, `presentation/catalogue/providers.py`, `presentation/households/account_directory.py`, `adapters/sqlite_households/catalogue.py`, `adapters/sqlite_households/accounts.py` |
| Tariff and rates | Save or explicitly copy a tariff, or confirm a rate change. Charge corrections occur only for the explicit correction option. | `presentation/catalogue/tariffs.py`, `presentation/catalogue/shared_plans.py`, `adapters/sqlite_households/plans.py`, `adapters/household_tariffs.py` |
| Personal account and payment account | Save each account independently, or confirm the payment-account replacement that atomically inserts its selected new account records. | `presentation/households/account_directory.py`, `presentation/households/accounts.py`, `presentation/households/service_changes.py`, `adapters/sqlite_households/accounts.py`, `adapters/sqlite_households/payment_accounts.py` |
| Connection, lifecycle and assignment | Submit the catalogue connection or provider change, or confirm the retained lifecycle or assignment form. Connection and provider changes recheck physical meter eligibility and persist assignment and binding facts together. Confirming a due dated handoff commits its retiring charge with the provider change. | `presentation/households/service_connection.py`, `presentation/households/service_changes.py`, `adapters/household_periods.py`, `adapters/sqlite_households/subscription_configuration.py`, `adapters/sqlite_households/subscriptions.py` |
| Meter and readings | Explicit installation submits the stream, owned installation, episode and opening together. Rebinding, removal, resumption and due opening readings use separate submissions. A child installation save persists even when its parent connection is later cancelled. Final readings use an exact dated settlement form from Services, Meters or archive management. | `presentation/households/terminal.py`, `presentation/households/meters.py`, `presentation/households/service_changes.py`, `adapters/household_metering.py`, `adapters/sqlite_metering.py` |
| Reporting offsets | Save the database-wide offset in Settings or submit the provider override or inheritance choice. The same transaction retains any openings reached under the old or new schedule. | `presentation/settings/screen.py`, `presentation/catalogue/providers.py`, `adapters/sqlite_households/reporting_month.py` |
| Period, readings and charge | Submit available ordinary inputs for the open month, correct eligible saved readings there, or submit the provider’s billed amount for an eligible charge. | `presentation/entry_forms.py`, `adapters/household_periods.py`, `adapters/household_ledger.py` |
| Ledger facts | Submit the selected payment, adjustment, reversal, skip or skip cancellation. | `presentation/entry_forms.py`, `presentation/navigation.py`, `presentation/households/accounts.py`, `adapters/household_ledger.py` |

An installation saved from a connection form remains when that form is later cancelled.
