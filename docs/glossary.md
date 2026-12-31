# Utility Tracker glossary

Use the Ukrainian terms to identify the corresponding concepts in the app.

## Homes and services

| Term | Meaning |
| --- | --- |
| Initial setup (початкова конфігурація) | Creates an empty catalogue. You then create a household and connect its services. |
| Configured installation (налаштована інсталяція) | A database that has completed setup and retains the identities and versions of any selected presets. |
| Household (оселя) | The home whose meters, accounts and history you are viewing. |
| Service preset (шаблон послуги) | A versioned starting configuration for a service, including its channels and tariff components. |
| Service (послуга) | A connection in one household. Two homes can use the same tariff and still have separate services. |
| Payment account (платіжний особовий рахунок) | The provider account that carries the debt or credit. |
| Reading submission account (особовий рахунок подання показників) | The account used to report readings. For gas, the distributor may collect readings while the supplier collects payment. |

## Readings and tariffs

| Term | Meaning |
| --- | --- |
| Period (період) | The calendar month a reading or charge belongs to, stored as `YYYY-MM`. |
| Open reporting month (відкритий звітний місяць) | The month that accepts ordinary readings. It can be open even after you have submitted everything. |
| Monthly entry (введення за період) | The readings and monthly supplier amounts you save for a period. |
| Meter group (група лічильника) | The active channels of one meter, such as day and night. |
| Tariff effective date (дата набрання чинності тарифом) | The first day the new rate applies. |

## Charges and money

| Term | Meaning |
| --- | --- |
| Charge (нарахування) | A new amount owed for one service in one period. |
| Amount due (сума до сплати) | The balance shown on a bill. It may include an earlier debt or credit. Recording this whole amount as a new charge can count old debt twice. |
| Obligation basis (основа зобов’язання) | The amount used to determine the charge, either the app’s calculation or the supplier’s figure. |
| Payment (платіж) | Money actually paid into an account. |
| Payment amount selection (вибір суми платежу) | The calculated amount, the supplier’s amount or a custom amount chosen when recording payment. |
| Balance (баланс) | The account’s net position. A positive balance means credit and a negative balance means debt. |
| Overpayment (переплата) | Credit left on the same account after earlier charges are covered. |
| Covered by credit (покрито переплатою) | An earlier overpayment covered the charge without a new payment. |
| Skip (пропуск) | Suppresses the obligation and reminder without creating a payment or spending credit. |
| Undo skip (скасування пропуску) | Restores the obligation. Available credit can then cover it. |
| Balance adjustment (коригування балансу) | A manually confirmed debt or credit from outside the recorded history. |
| Reversal (скасування фінансового факту) | A separate entry cancelling a payment, skip or adjustment in full. The original stays in the history. |

### Ukrainian wording

| Use | Avoid for this meaning |
| --- | --- |
| Нарахування | Платіжка, оплата |
| Сума до сплати | Нарахування за період |
| Переплата | Пропуск, аванс-статус |
| Пропуск | Переплата, аванс |

For detailed rules, see the [service model](service-model.md), [rate changes](service-model.md#rate-changes-within-a-month),
[monthly readings](household-integration-spec.md#periods-and-readings) and [payments](household-integration-spec.md#payments-and-accounts).
