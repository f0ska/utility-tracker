# Комунальні розрахунки

Модель обліку показників, нарахувань, платежів і взаєморозрахунків за
комунальними послугами.

## Language

**Період**:

A calendar month in `YYYY-MM` form for which utility readings, quantities,
charges and payments are recorded.

**Послуга**:

A catalog entry representing one provider charge. A utility may be metered,
fixed, quantity-based, or billed-only.

**Введення за період**:

The complete set of editable meter readings and charge quantities submitted
for a period. Billed-only amounts are not meter readings and do not belong to
period entry.

**Група лічильника**:

All active channels of one utility meter for a period. A meter group is either
entirely populated or entirely empty.

**Нарахування**:

Сума, яку належить сплатити за одну послугу в одному періоді. Нарахування не
є платежем і не містить статус оплати.
_Avoid_: платіжка, оплата

**Сума до сплати**:

Стан взаєморозрахунків у рахунку постачальника на момент його формування. Може
містити попередній борг або переплату й тому не є новим нарахуванням за період.
_Avoid_: нарахування за період

**Основа зобов’язання**:

Сума, яку конкретна послуга використовує як нове зобов’язання періоду:
власний розрахунок за поданими показниками або нарахування постачальника.

**Платіж**:

Фактично внесена сума за послугу. Платіж є окремим фактом і не перезаписує
нарахування.

**Переплата**:

Додатний грошовий кредит, що залишився після покриття нарахувань і переноситься
на наступні періоди того самого особового рахунку (`account_key`).
_Avoid_: пропуск, аванс-статус

**Покрито переплатою**:

Стан нарахування, яке погашено перенесеним кредитом, а не новим платежем цього
періоду.

**Пропуск**:

Явне виключення нарахування з нагадувань без платежу та без зміни грошового
балансу.
_Avoid_: переплата, аванс

**Баланс**:

Різниця між доступними платежами та нарахуваннями одного особового рахунку;
додатне значення є переплатою, від’ємне — боргом.

**Вибір суми платежу**:

The source selected for a payment amount: calculated, billed, or custom.

**Період дії тарифу**:

The first period from which a tariff rate applies.
