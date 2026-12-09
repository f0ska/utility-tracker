# Deferred service catalogue and household work

GTK supports household subscriptions and dated provider closure through the shared catalogue. Tariff replacement and migration of real data remain follow-up work. The [service model](service-model.md) defines the shared records and dated household assignments.

## Connect a household

Choose a catalogue service, one of its providers, a compatible tariff or monthly provider amount, and the household's own personal account. Map the household's measurement sources for a metered subscription. Two households can share the same provider and tariff while keeping independent subscriptions and accounts.

## End service availability

A provider can stop operating altogether, end one offering, or stop serving particular households. Keep these operations distinct. A provider that leaves one city can remain available to households elsewhere. Model availability by address only when the application needs to infer it.

Use the first month without service as the cutoff. A January cutoff still permits the December reporting and billing cycle. From January onward, prevent new reading submissions and charges under the ended subscription. Preserve historical readings and charges, including the ability to settle bills already issued. A physical meter can remain in use for other services or for a later subscription.

Handle each household independently. On the affected household's dashboard, show the service, provider and cutoff month. Offer two links:

- **«Змінити постачальника»** opens the provider, tariff and personal-account selection with the affected household and service preselected.
- **«Припинити послугу»** opens confirmation for ending that household's subscription.

Navigation leaves the choice to the user. Apply each change only after confirmation for that household. Bulk reassignment is outside this design.

In GTK, open the Providers tab of «Послуги й тарифи» to preview and confirm the first inactive month for a provider or one exact offering. Existing tariff links remain available. A dashboard action starts in the earliest editable month affected by the cutoff and keeps the configured cutoff visible when that month differs.

If a cutoff leaves an eligible final month unsaved, open its readings form from the selected meter after that calendar month ends. The shortcut remains available when a replacement service is active after a gap. Submit the final readings before installing the meter for the replacement service with fresh opening readings.

## Deactivate or delete

Define the operation's scope before applying it. Deactivating a provider, one provider-service relationship, a global service, and one household subscription affect different records.

Allow permanent deletion only after checking for dependent saved records. A subscription may have no charges yet while its account has a payment, opening balance, adjustment or other ledger activity. Preserve all records involved in saved history and use deactivation for those cases. If a removable object still has configured household subscriptions, show the affected households and require confirmation before removing the links. Keep shared accounts and meters available to their remaining users. The exact delete eligibility rules still need design and verification.

A dated price change belongs to the existing tariff. A structurally different tariff gets its own identity and a later household assignment. Archive obsolete tariffs for historical lookup and handle any move to the new tariff per household.

## Migrate existing accounting

Once the new interfaces are ready, read a copy of the archive application's database and populate a separate empty destination. Use explicit mappings for providers, services, tariffs and meters. Reconcile readings, charges, payments and balances before cutover. Keep the archive application and its database available separately. Retire the previous-accounting UI and compatibility paths from the new application after reconciliation.
