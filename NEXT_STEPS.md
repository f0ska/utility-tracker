# Наступні кроки

Оновлено після merge `refactor/normalized-period-workflow` у `master`.
Поточний baseline: 116 тестів, normalized read-модель використовується для
dashboard/history/details/reminders/export, але введення built-in показників і
архівне редагування ще мають legacy write path.

## Головне правило перед Qt

Read-only Qt shell/dashboard можна створити раніше, але Qt-форми введення не
починати, доки GTK і майбутній Qt не матимуть одного catalog-driven editor та
одного normalized workflow. Qt має бути UI-adapter, а не друга реалізація
бізнес-логіки.

## 1. Unified normalized period editor

Створити нову гілку, рекомендована назва:
`refactor/normalized-period-entry`.

Додати framework-neutral typed projection для побудови форми періоду:

- активні послуги та їх capabilities;
- активні канали лічильника в catalog order;
- одиниці виміру, назви та поточні значення;
- quantity fields і normalized defaults;
- billed-only поля;
- ознаки доступності редагування/видалення;
- effective period і validation metadata.

Додати єдину атомарну команду save/amend для built-in і custom services:

- `Decimal` end-to-end, без проміжних `float`;
- один transaction boundary для всіх послуг форми;
- усі зонні показники порожні або всі заповнені; partial state заборонений;
- partial patch існуючого повного періоду дозволений;
- quantity components вимагають значення/default;
- billed-only не запускає програмний розрахунок;
- редагування показника із пізнішою історією відхиляється;
- paid/billed/status не перезаписуються перерахунком.

Після цього перевести GTK entry dialog на typed projection/command. У
`app.py` не повинно залишитися `UtilityService.register_readings`,
`UtilityCalculator` або `db.get/save_reading` для звичайного введення.

## 2. Application facade і composition root

Винести створення SQLite-залежностей із GTK у спільний composition root.
Сформувати невеликий `ApplicationServices`/use-case interface для:

- dashboard та history;
- period editor/save/amend/delete;
- payments і billed amounts;
- tariff settings;
- accounts;
- quick report та export.

Інжектувати connection factory і clock. GTK/Qt повинні лише показувати typed
models, передавати commands і відображати typed errors.

Тарифну owner/recalculation orchestration винести з `app.py` за однією командою.
Не викликати приватний `_save_utility` одного SQLite adapter з іншого adapter.

## 3. Завершити normalized mutation paths

- Додати явні `amend_period_inputs` і `delete_period` із транзакційними тестами.
- Перевести archive editor з wide legacy record на typed normalized editor.
- Визначити точний scope видалення mixed/custom періоду в confirmation UI.
- Перевести accounts на catalog-driven reader/workflow зі спільним
  `account_key`; custom services мають з'являтися автоматично.
- Винести payment choice (`calculated`/`billed`/`custom`) та paid date з GTK;
  використовувати injected clock з timezone Europe/Kyiv.

## 4. Legacy retirement

Backfill залишити як одноразовий compatibility importer, але прибрати legacy з
активного runtime після cutover:

- durable marker, що normalized storage став authoritative;
- integration test, де mutations legacy `readings`/`tariffs` заборонені;
- parity fixtures для billed/paid/status, tariff history, NULL tariff gaps,
  quantity defaults і custom services;
- rollback test перерваної міграції та idempotent restart;
- прибрати dead `_export_to_excel_legacy` і його imports;
- прибрати застарілі `UtilityService`, legacy repository/calculator/reminder/
  messenger paths після зникнення call sites;
- скоротити `db.py` до connection/migration infrastructure та іменованого
  legacy importer.

Фізично видаляти legacy-таблиці одразу не потрібно.

## 5. Qt

Qt робити окремою feature-гілкою після кроків 1–2. Рекомендований порядок
екранів:

1. read-only dashboard і details;
2. history та export;
3. typed period entry/editor;
4. billed/payment actions;
5. tariffs і accounts;
6. archive amend/delete.

GTK лишається контрольним UI до функціонального parity.

## Заплановані доменні розширення

- електрика: вибір 1/2/3 зон;
- гаряча вода: лічильник, тарифи та можлива абонплата;
- ОСББ/ЖЕК: fixed або quantity-by-area компоненти;
- квартирне теплопостачання з відомим власним лічильником — metered/quantity;
- будинкове теплопостачання, де мешканець отримує готовий рахунок, —
  `billed_only`, аналогічно вивозу сміття.

## Quick report policy

Швидкий звіт — presentation/integration policy, не billing logic:

- показувати лише послуги з активним лічильником;
- електрика: `рахунок показник`, `рахунок ніч день` або
  `рахунок ніч день пік` відповідно до активних каналів;
- газ і вода: рахунок та показник копіюються окремо;
- custom/невідомі інтеграції: атомарні окремі copy actions без вигаданого
  універсального формату.

## Gate для кожного етапу

- повний `python -m unittest discover -s tests -q`;
- compile check;
- migration/rollback та transaction tests пропорційно змінам;
- advisor-pass для schema, migration, calculation і payment changes;
- чисте дерево та відсутність локальних БД, логів, IDE-файлів і персональних
  даних у git.
