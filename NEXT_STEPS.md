# Наступні кроки

Оновлено 2026-07-23 на гілці `refactor/normalized-period-entry`.

Поточний стан:

- normalized storage є runtime authority;
- GTK працює через framework-neutral `DesktopWorkflow`;
- введення періоду, тарифи, рахунки, історія, деталі та Excel catalog-driven;
- платежі, пропуски, коригування й скасування є immutable ledger facts;
- Account Ledger є єдиним власником фінансових команд і settlement projection;
- 170 тестів після поглиблення ledger module.

## Головне правило перед Qt

Qt має бути другим UI adapter до тієї самої desktop interface. Бізнес-правила,
SQLite-запити та фінансові інваріанти не дублюються у Qt.

## Архітектурна черга перед Qt

1. Розділити account-level баланс і service-local status/actions для послуг зі
   спільним `account_key`; sibling-послуга не повинна отримувати чужий платіж,
   пропуск або дію скасування.
2. Завершити contract hardening Account Ledger:
   scoped commands, rollback/idempotency, invalid input і snapshot tests.
3. Прибрати мертві delete/reset mutation paths і перейменувати скасування
   пропуску відповідно до доменної мови.
4. Типізувати action, refresh, tone і row-role presentation protocol.
5. Декомпозувати implementation `DesktopWorkflow`, зберігши одну зовнішню
   interface відповідно до ADR-0001.
6. Розділити GTK adapter за екранами й додати conformance tests:
   усі actions підключені, усі sections рендеряться, refresh effects виконані.
7. Провести фінальний Qt-readiness review і зафіксувати parity checklist.

## Qt parity checklist

Рекомендований порядок tracer slices:

1. dashboard і details;
2. history та export;
3. period entry;
4. provider amounts і payment actions;
5. tariffs та accounts;
6. balance corrections і immutable reversals.

GTK лишається контрольним adapter до функціонального parity.

## Заплановані доменні розширення

- електрика: вибір 1/2/3 зон;
- гаряча вода: лічильник, тарифи та можлива абонплата;
- ОСББ/ЖЕК: fixed або quantity-by-area складові;
- квартирне теплопостачання з власним лічильником;
- будинкове теплопостачання як `billed_only`.

## Gate для кожного етапу

- `python -m unittest discover -s tests -q`;
- compile check і `git diff --check`;
- migration/rollback tests пропорційно schema changes;
- contract tests через публічну interface module;
- чисте дерево без локальних БД, логів, IDE-файлів і персональних даних.
