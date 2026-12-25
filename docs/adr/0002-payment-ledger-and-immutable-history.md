# Payment ledger and immutable history

## Status

Accepted

Charges, payments and skips are recorded as separate facts; settlement status,
debt and overpayment are derived per `account_key`, applying available money to
the oldest charge first. Historical readings are immutable, except that readings of the
previous calendar month can be corrected under the
[period rules](../household-integration-spec.md#periods-and-readings).
Tariff corrections may recalculate the exact immediately previous
calendar-month charge regardless of payment, overpayment, or adjustment facts;
older, current and future snapshots are never rewritten. Tariff corrections
never rewrite ledger facts, although the derived settlement can change when a
corrected charge is projected.
We chose a ledger over mutable `paid/status` fields because overpayment
must carry a real amount into later periods, whereas a skip only suppresses the
obligation/reminder and must never create or consume money.

Payment and skip facts are append-only. A correction must be represented by a
new compensating fact rather than updating or deleting history. The account
identity on each saved charge is frozen so historical money cannot become detached
from its obligations. Household service account assignments may change only from an
explicit calendar month without rewriting saved charges. Each old account retains
its debt/credit and remains separately payable without implicit transfer. See
[household ownership](../household-integration-spec.md). A period status is the final
oldest-first allocation result; its period balance is explicitly an as-of-time
value and may therefore predate a later payment that eventually settled it.

Existing legacy `PREPAID` rows migrate as skips because their historical credit
amount is unknowable. Each utility declares whether its period obligation is
based on the submitted-reading calculation or the provider’s period charge,
with the other value as a fallback. A provider “amount due” balance snapshot is
informational and must not be added to the ledger as a new period obligation.

The normalized read projections intentionally no longer expose legacy
`paid/status/paid_date` fields. Those physical columns remain temporarily as
inert migration compatibility storage and are not runtime financial authority;
dropping them requires a later SQLite table rebuild.

A mistaken payment, skip or balance adjustment is corrected by an immutable
full reversal that references the original fact. A corrected value is then
recorded as a new fact. Credit coverage is a derived allocation state and is
never directly reversed.

The Account Ledger module is the sole owner of payment, skip, balance
adjustment and reversal commands, as well as settlement projections. Period
storage owns readings, calculated charges and provider amounts. Financial
commands identify a charge by period and service key; the ledger resolves its
frozen account identity inside the same transaction. Account-wide balance
adjustments identify the account directly.
