# Наступні кроки

Оновлено 2026-07-24 на гілці `feature/qt-dashboard-details`.

Поточний стан:

- Qt bootstrap, `dashboard + details`, `history + export`, `period entry`,
  `provider amounts + payments`, `tariffs + accounts` і
  `balance corrections + reversals` tracer slices
  завершено: окремий
  `app_qt.py`, `PySide6-Essentials==6.11.1`, isolated preview-БД,
  production path rejection, Qt shell, навігація з правильним
  details-origin, швидкий звіт, clipboard, атомарний Excel export,
  спільні з GTK parity cases і 53 offscreen conformance-тести;
- перед першим Qt write workflow додано атомарну SQLite preview-підготовку
  через backup API, `integrity_check`, restore drill та process-lifetime
  writer lock за inode для обох entrypoint;
- normalized storage є runtime authority;
- GTK працює через framework-neutral `DesktopWorkflow`;
- введення періоду, тарифи, рахунки, історія, деталі та Excel catalog-driven;
- платежі, пропуски, коригування й скасування є immutable ledger facts;
- Account Ledger є єдиним власником фінансових команд і settlement projection;
- платіжні рахунки постачальника й оператора розподілу газу розділені, а
  рахунок подання показників моделюється окремо;
- Account Ledger підтримує повторні append-only цикли
  `skip → reversal → skip`;
- GTK shell застосовує всі workflow `RefreshTarget` через один перевірений
  router, включно з умовним оновленням відкритих деталей;
- Dashboard виділено в окремий GTK-модуль з interface `widget`/`refresh` і
  callback seam; widget/signal conformance перевіряється під Xvfb;
- History також виділено в GTK-модуль; details/export callbacks, disabled
  actions і всі status tones перевіряються під Xvfb;
- Tariffs form виділено без перенесення recalculation policy з shell;
  submission baseline, raw values і validation focus перевіряються під Xvfb;
- Accounts form виділено з точними account-key callbacks для balance
  adjustments, raw submission та validation focus;
- Details виділено з summary/settlement tables, utility tabs і navigation
  callback; table roles та повторний render перевіряються під Xvfb;
- Period Form виділено з dynamic utility groups, readonly/lock metadata,
  fixed period snapshot, raw submission та validation focus;
- Billed і Payment Forms виділено з raw monetary input, payment-choice
  invariants, custom amount state та validation focus;
- Payment Cancellation і Balance Adjustment Forms виділено з immutable IDs,
  raw reasons/amounts, reversal callbacks та field-aware focus;
- Quick Report і Export Form виділено з точним clipboard payload, period-range
  submission та fail-fast інваріантами export defaults;
- DesktopWorkflow seam закріплено чотирма typed capability contracts
  (`read`, `period`, `billing`, `settings`) і composite лише для composition;
- GTK clipboard і export delivery effects локалізовано в одному модулі;
  chooser cancellation відрізняється від backend failure, а local-path,
  extension та workbook-save policy перевіряються через interface;
- 187 framework-neutral тестів і 58 GTK conformance-тестів;
- `basedpyright` перевіряє framework-neutral production-код і тести в режимі
  `standard`; diagnostic baseline повністю видалено (73 → 0).
- глобальний `strict` поки створює непропорційний шум на неанотованих
  SQLite/GTK seams; 13 чистих core-модулів закріплено як strict islands;

## Головне правило перед Qt

Qt має бути другим UI adapter до тієї самої desktop interface. Бізнес-правила,
SQLite-запити та фінансові інваріанти не дублюються у Qt.

## Qt-readiness verdict

Критичних архітектурних блокерів немає. Qt можна починати з tracer slice
`dashboard + details`: shell отримує typed `DesktopReadWorkflows`, а screen
adapters залежать від вужчих локальних interfaces.

Спільний adapter parity harness створюється разом із першим Qt slice, коли seam
матиме два реальні adapters. Shell orchestration поглиблюється лише після
появи фактичного дублювання між GTK і Qt.

## Qt parity checklist

Детальний порядок, gates і definition of done:
[`QT_INTEGRATION_PLAN.md`](QT_INTEGRATION_PLAN.md).

Onboarding v1 is implemented: it selects built-in services and optional
accounts only, without initial values, readings, baselines, periods, or
financial facts. The next delivery work is installer/update and native Windows
locking gates. Packaged Qt has its own durable production database and never
imports GTK data automatically.

Qt delivery automation now has native Windows portable-ZIP and Ubuntu 22.04
AppImage build/verification paths, including external storage persistence and
native lock lifecycle gates. The tracked MIT `LICENSE` satisfies the delivery
inventory; packaging still intentionally fails closed if it is removed.

GTK лишається контрольним adapter до функціонального parity.

## Напрям запуску й доставки

Після parity GTK і Qt лишаються паралельними UI-адаптерами:

- GTK запускається з source на Linux через `app_gtk.py` за наявності системних
  Python/GTK-залежностей;
- Qt запускається з source через `app_qt.py`;
- GitHub Actions збирає Qt нативно для кожної ОС;
- Linux-артефакт — AppImage;
- Windows-артефакт — PyInstaller `onedir` у portable ZIP;
- workflow artifacts доступні для перевірки збірок, а version tags публікують
  перевірені артефакти в GitHub Release.

Обидва UI можуть використовувати одну production DB після runtime switch, але
startup lock/detection не дозволяє їм писати в неї одночасно.

## Заплановані доменні розширення

- майбутня архітектура: `Household → Accounts → Service / Provider / TariffPlan`;
  Household володіє особовими рахунками, а Account лишається конкретним
  договором/номером рахунку цього Household. Provider моделює компанію
  незалежно від Account; історія тарифів належить TariffPlan/Service, а
  Account посилається на застосовний план. Це уникне дублювання, коли два
  Household мають спільного Provider, але різні номери рахунків і подекуди
  різні тарифні плани. Це лише roadmap, без реалізації цих сутностей зараз.
- кілька домоволодінь: додавання та перемикання активного домоволодіння;
- електрика: вибір 1/2/3 зон;
- гаряча вода: лічильник, тарифи та можлива абонплата;
- ОСББ/ЖЕК: fixed або quantity-by-area складові;
- квартирне теплопостачання з власним лічильником;
- будинкове теплопостачання як `billed_only`.
- custom Service Preset creation and custom tariff components;
- effective-dated service disable/reactivate;
- separate Meter Replacement events and physical meter registers.
- Quick Report: показувати попередній показник разом із поточним, щоб дані
  можна було звірити з відповідями ботів постачальників.
- кнопка «Оплатити обране» для одночасної оплати вибраних нарахувань.
- зміни тарифу всередині billing-місяця вже ділять fixed і quantity складові
  пропорційно календарним дням; межі та збережені інтервали видно в деталях і
  Excel, а незмінні ставки не створюють зайвих сегментів.
- для поділених тарифів: зафіксувати окрему політику округлення кожного
  постачальника/компанії.

## Gate для кожного етапу

- `python -m unittest discover -s tests -q`;
- `xvfb-run -a python -m unittest discover -s tests -p 'gtk_*_conformance.py' -q`;
- `basedpyright` без нових diagnostics;
- `ruff check .`;
- compile check і `git diff --check`;
- migration/rollback tests пропорційно schema changes;
- contract tests через публічну interface module;
- чисте дерево без локальних БД, логів, IDE-файлів і персональних даних.
# Future service lifecycle (not implemented)

Activation will be effective-dated: a service may be disabled or reactivated
from the next period while its history remains intact. Reactivating the same
meter will carry its last reading and use the reactivation tariff. Meter
replacement will be a separate event with physical meter registers and no
bridging of readings between meters.

Creating custom services or custom Service Presets is future-only; v1 accepts
only the five built-in versioned presets.
