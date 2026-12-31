# Комунальні розрахунки

Модель обліку показників, нарахувань, платежів і взаєморозрахунків за
комунальними послугами.

## Language

**Шаблон послуги (Service Preset)**:

Версійне, повне вбудоване визначення послуги: її канали лічильника, складові
тарифу, рахунки та правила нарахування. У v1 доступні electricity, gas,
gas_dist, water і garbage. Шаблон не є рядком SQL-каталогу і не змінює вже
збережене походження вибраного шаблону автоматично.

**Початкова конфігурація**:

The setup of a new database. An ordinary launch publishes an empty catalogue, and the
household is created afterwards. It creates no
periods, charges, payments or monetary opening facts.

**Household workspace and service instance**:

A stable household owns business periods, services, financial accounts, charges,
ledger facts and outputs. A preset classifies an instance; it is not the instance ID.
Suppliers, catalogue services and tariff plans are shared configuration. Selection is explicit and
survives restart; selecting an existing metering household does not adopt legacy
services or money. Account assignments and activity are month-effective; saved
charge identity remains frozen and old accounts remain separately payable.
See [the household contract](docs/household-integration-spec.md).

**Налаштована інсталяція**:

База даних, у якій початкова конфігурація завершена та збережено її походження
(ідентичності й версії вибраних шаблонів).

**Період**:

A calendar month in `YYYY-MM` form for which utility readings, quantities,
charges and payments are recorded.

**Послуга**:

A household's own service, based on a catalogue service or a built-in preset. It is
metered, fixed, or billed by a monthly provider amount. Quantity-based services remain
only in older history.
See [the service model](docs/service-model.md).

**Платіжний особовий рахунок**:

Особовий рахунок у постачальника, на який сплачують зобов’язання конкретної
послуги. Баланс, борг і переплата ведуться окремо для кожного платіжного
особового рахунку.

**Особовий рахунок подання показників**:

Особовий рахунок у компанії, яка приймає показники лічильника. Він може
відрізнятися від платіжного особового рахунку послуги та збігатися з платіжним
рахунком іншої послуги. Для газу показники приймає оператор розподілу, тоді як
оплату за спожитий газ отримує постачальник.

**Відкритий звітний місяць**:

The latest reporting month opened for ordinary entry in a household. A later
opening closes the preceding month permanently. An open month can be incomplete
or complete, and individual fields can have later opening dates. A service's
offset comes from the company of its reading submission account when configured,
or from the service provider otherwise.

**Введення за період**:

The readings and required monthly provider amounts submitted for a reporting
month. Entry can be partial. A service is ready for charging once all of its
required inputs are available.

**Група лічильника**:

All active channels of one utility meter for a period. Channels can be entered
separately. A service using the meter needs the whole group for calculation.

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
Для послуги з власним лічильником типовою основою є власний розрахунок.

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

**Скасування пропуску**:

Компенсувальний факт, який повертає помилково пропущене нарахування до
взаєморозрахунків. Якщо на рахунку є достатня переплата, повернене нарахування
отримує стан «Покрито переплатою».

**Коригування балансу**:

Підтверджена вручну зміна балансу особового рахунку, яка відображає борг або
переплату, що виникли поза доступною історією. Коригування не є платежем чи
нарахуванням; помилка виправляється окремим компенсувальним коригуванням.

**Скасування фінансового факту**:

Незмінний компенсувальний запис, що повністю припиняє дію помилкового платежу,
пропуску або коригування балансу. Оригінальний факт зберігається; правильне
значення вводиться новим окремим фактом.

**Баланс**:

Різниця між доступними платежами та нарахуваннями одного особового рахунку;
додатне значення є переплатою, від’ємне — боргом.

**Вибір суми платежу**:

The source selected for a payment amount: calculated, billed, or custom.

**Дата набрання чинності тарифом**:

Канонічна повна дата у форматі ISO `YYYY-MM-DD`, від якої нова ставка діє
включно. Для кожної складової тарифу в редагованому місяці можливе не більше
одного перевизначення після першого дня місяця; зміна дати замінює попереднє
перевизначення. Вибір значення на початок місяця прибирає перевизначення
всередині місяця. Кількості й суми в місяці переходу обчислюються за
поділом за календарними днями та
[правилом округлення рядків поділу](docs/service-model.md#rate-changes-within-a-month); для незмінених місяців або місяців з однією ставкою
застосовується звичайний розрахунок.
