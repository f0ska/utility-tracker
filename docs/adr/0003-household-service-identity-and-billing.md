# Household service identity and billing

## Status

Accepted

## Context

A household needs to retain one service through provider, account, tariff and
billing changes. A service type or provider offering cannot provide that identity:
multiple independently named services can share a category, and a provider can
change. Some providers charge a recurring fixed amount; others supply a different
amount each month without a tariff or a consumption quantity. Historical
charges and financial facts must remain meaningful when configuration changes.

## Decision

Providers, catalogue services and tariffs are shared global identities. An
explicit provider-service relationship records availability; a tariff belongs
to both provider and catalogue service. Each household owns subscriptions with
dated assignments selecting provider, account, billing method and, when
required, plan. A subscription retains its identity through those changes; a
different catalogue service requires a new subscription. Same-title entries and
subscriptions may have distinct identities. Physical meters belong to
households, and explicit dated bindings select sources for metered roles.

Two apartments can share one electricity provider, catalogue service and
one-zone tariff while maintaining distinct subscriptions, accounts and meters.
A change to one subscription does not change the other. Matching units alone do
not make a tariff for another catalogue service valid.

Support metered calculation, recurring fixed amounts and monthly provider
amounts. Metered and fixed assignments require appropriate plans. Monthly
amount assignments have no plan or bindings; each period requires its own
finite nonnegative amount and records no calculated line or rate. Existing
quantity configurations remain readable only as legacy compatibility state;
future configuration requires an explicit dated replacement.

Saved charges freeze their catalogue service, provider, method, account and provenance. Dated
changes preserve prior charges and ledger facts, and do not transfer old account
balances. The existing ledger and previous-month correction policy in
[ADR 0002](0002-payment-ledger-and-immutable-history.md) continues to apply.

Household configuration, metering, period storage and ledger retain their
separate mutation responsibilities. Existing type/offering DTOs and commands
remain at compatibility boundaries for old screens and import. They do not
constrain canonical identities. UI redesign is deferred.

## Consequences

Version 2 storage permits absent legacy preset and plan references where
appropriate, records direct provider and method ownership, and retains legacy
catalogue evidence. New provenance captures the configuration and source
snapshots needed for history without consulting mutable catalogue labels.
Historical payloads and saved quantity charges remain readable without
recalculation.

Version 1 derived household output requires regeneration, not an implicit
in-place upgrade. An explicit offline isolated-copy rebuild validates the known
schema and guards, preserves source rows and provenance, and recreates derived
output transactionally. Unknown structures abort the operation; failures roll
back. The source database is never opened for writes. See the
[service model](../service-model.md) for relationships, transition rules and
regeneration constraints.

Migration manifest version 3 explicitly declares suppliers, personal accounts,
catalogue services, provider-service relationships, tariffs and source
mappings, plus meter metadata and lifecycle evidence. Migration creates or
exactly reuses those identities and creates subscriptions and meters atomically;
it never infers ownership from names or account text. Shared tariff mappings
must have equivalent components and full dated rate schedules. Historical
quantity plans remain evidence, while any future fixed or monthly configuration
is explicitly supplied.
