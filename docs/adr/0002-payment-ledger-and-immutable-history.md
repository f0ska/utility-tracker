# Payment ledger and immutable history

## Status

Accepted

Charges, payments and skips are recorded as separate facts; settlement status,
debt and overpayment are derived per `account_key`, applying available money to
the oldest charge first. Historical readings are immutable in normal UI flows,
while tariff corrections create recalculated charges without rewriting payment
facts. We chose a ledger over mutable `paid/status` fields because overpayment
must carry a real amount into later periods, whereas a skip only suppresses the
obligation/reminder and must never create or consume money.

Payment and skip facts are append-only. A correction must be represented by a
new compensating fact rather than updating or deleting history. The account
identity of a service is frozen after its first charge so that historical money
cannot become detached from its obligations. A period status is the final
oldest-first allocation result; its period balance is explicitly an as-of-time
value and may therefore predate a later payment that eventually settled it.

Existing legacy `PREPAID` rows migrate as skips because their historical credit
amount is unknowable. A company-billed amount is the obligation when present;
otherwise the calculated amount is used.

The normalized read projections intentionally no longer expose legacy
`paid/status/paid_date` fields. Those physical columns remain temporarily as
inert migration compatibility storage and are not runtime financial authority;
dropping them requires a later SQLite table rebuild.
