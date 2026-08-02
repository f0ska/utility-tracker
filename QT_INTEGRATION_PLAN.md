# План інтеграції Qt

## Мета

Додати PySide6 як другий desktop UI adapter до наявного framework-neutral
`DesktopWorkflow`. GTK залишається контрольним adapter і стандартним
entrypoint, доки Qt не досягне повного функціонального parity.

Qt не імпортує SQLite adapters, `db`, billing або ledger напряму. Усі читання,
команди, validation errors і refresh effects проходять через typed capability
contracts з `application.desktop_interfaces`.

## Прийняті рішення

### Binding: PySide6

- офіційний Qt for Python binding;
- LGPLv3/GPL/commercial licensing дає гнучкіший шлях поширення, ніж GPL-only
  open-source ліцензія PyQt6;
- пакет містить type stubs;
- Python 3.12 підтримується;
- headless gate використовує `QT_QPA_PLATFORM=offscreen`.

Qt-залежності живуть в окремому `requirements-qt.txt`, тому GTK-only install
не тягне Qt. У bootstrap-коміті фіксується точна перевірена версія (`==`):
спочатку перевіряється мінімальний `PySide6-Essentials` з потрібними
`QtCore`/`QtGui`/`QtWidgets`/`QtTest`; якщо його недостатньо — повний
`PySide6`. Версія обирається лише після import/offscreen smoke на Python 3.12,
а не вгадується наперед.

Bootstrap фіксує Qt/LGPL notices і compliance constraints для майбутнього
пакування, включно з relinkability. Конкретна реалізація installer/package
завершується на етапі runtime switch. Окрема project license потрібна, але
сама по собі не закриває ліцензійні вимоги Qt.

Офіційні джерела:

- [Qt for Python](https://doc.qt.io/qtforpython/)
- [Qt licensing](https://www.qt.io/licensing)
- [Qt Platform Abstraction](https://doc.qt.io/qt-6/qpa.html)

### Структура adapter

GTK поки залишається в `ui/`, щоб не створювати великий rename diff.
Qt створюється окремим пакетом:

```text
qt_app.py                    # experimental entrypoint
qt_ui/
  __init__.py
  shell.py                   # QApplication/QMainWindow, navigation
  dashboard.py               # narrow dashboard interface
  details.py                 # DetailsScreen projection
  reporting_forms.py         # quick report та export form
  effects.py                 # Qt clipboard/file chooser
  styles.py                  # Qt stylesheet only
tests/
  qt_dashboard_conformance.py
  qt_details_conformance.py
  qt_shell_conformance.py
  parity/
    dashboard_cases.py       # shared observable cases, not widget helpers
    details_cases.py
```

Screen adapters залежать від вузьких локальних interfaces. Лише Qt shell
отримує потрібний application capability contract. Qt-specific widgets,
signals, clipboard і dialogs не потрапляють в `application/`.

### Стратегія запуску

- `python app.py` продовжує запускати GTK;
- `python qt_app.py` запускає packaged Qt з власною durable БД; `--database
  PATH` лишається явним isolated preview;
- packaged Qt використовує окремий namespace `utilitytracker-qt` у Linux XDG
  data location або Windows `LOCALAPPDATA`, без artifact, temp, `APPDATA` чи
  іншого fallback; GTK data не імпортується автоматично;
- preview відхиляє packaged location і conservative set усіх можливих GTK
  legacy paths перед будь-якою backup mutation; hardlink aliases не входять у
  supported lock/preview identity contract;
- automated tests завжди використовують тимчасову БД;
- для ручної перевірки GTK закривається, після чого узгоджена копія створюється
  через SQLite backup API (не файловим copy, небезпечним для WAL), і Qt працює
  лише з цією копією;
- перемикання стандартного entrypoint робиться лише після повного parity;
- GTK не видаляється під час Qt tracer slices.

## Gate для кожного Qt slice

```bash
python -m unittest discover -s tests -q
QT_QPA_PLATFORM=offscreen python -m unittest discover \
  -s tests -p 'qt_*_conformance.py' -q
xvfb-run -a python -m unittest \
  tests.gtk_accounts_conformance \
  tests.gtk_billing_forms_conformance \
  tests.gtk_dashboard_conformance \
  tests.gtk_details_conformance \
  tests.gtk_history_conformance \
  tests.gtk_ledger_forms_conformance \
  tests.gtk_period_form_conformance \
  tests.gtk_reporting_forms_conformance \
  tests.gtk_shell_effects_conformance \
  tests.gtk_tariffs_conformance -q
basedpyright
ruff check .
python -m compileall -q app.py qt_app.py database_safety.py core adapters application \
  presentation ui qt_ui tests
git diff --check
```

Qt tests використовують стандартний `unittest`, `QApplication` singleton і
прямі signal/button interactions. Driver після взаємодії викликає
`QApplication.processEvents()`, закриває widgets, виконує `deleteLater()` і
дренує deferred events. Dialogs/effects інжектуються як fakes, тому offscreen
tests ніколи не блокуються native modal dialog. `pytest-qt` не додається, доки
цих Qt test utilities достатньо.

## Рівні parity

**Screen-adapter parity** означає однакові presentation models, тексти, стани
та точні callback emissions. Для Dashboard cases перевіряють action key,
clipboard payload, quick-report callback і details navigation. Handler
майбутнього workflow ще може показати явне preview-повідомлення, але сам screen
adapter уже не має placeholder callback.

**End-to-end parity** означає, що callback доходить до реального workflow,
dialog/effect або mutation, а потрібний refresh повертається на екран. Воно
оголошується окремо після відповідного slice.

## Definition of done для tracer slice

Кожен slice завершений, коли:

1. Qt рендерить ті самі presentation models, що GTK.
2. Досягнуто screen-adapter parity для екранів slice.
3. Disabled/read-only стани й причини збігаються.
4. Validation error фокусує правильне поле.
5. Refresh effects застосовуються один раз у стабільному порядку.
6. Qt і GTK conformance використовують однакові observable parity cases.
7. У Qt немає SQL, ledger allocation або form parsing.
8. Нові Qt production-файли входять у basedpyright без baseline.
9. End-to-end parity явно перелічене; майбутні workflows не рахуються
   реалізованими лише через наявність кнопки.

## Етап 0 — Bootstrap PySide6

Статус: завершено 2026-07-26 на `PySide6-Essentials==6.11.1`.

Окремий малий коміт:

1. Додати окремий `requirements-qt.txt` з точною перевіреною версією
   `PySide6-Essentials` або, якщо smoke доведе потребу, повного `PySide6`.
2. Додати `qt_ui/__init__.py` і мінімальний `qt_app.py`.
3. Додати обов'язковий `--database PATH`; до runtime switch не мати
   production DB default.
4. Створити `QApplication` без показу business screen.
5. Записати Qt/LGPL notices і distribution/relinkability checklist.
6. Додати offscreen smoke test створення/закриття application.
7. Перевірити імпорт і platform plugin на цільовому Linux Mint.

Не переносити стилі, shell чи screen logic у bootstrap.

## Етап 1 — Dashboard + Details tracer

Статус: завершено 2026-07-26. Dashboard і Details мають спільні з GTK
observable parity cases; навігація Dashboard → Details → Back підключена до
реального `DesktopReadWorkflows`, а майбутні write/report actions показують
явне Qt preview-повідомлення.

### 1.1 Qt shell skeleton

- `QMainWindow`;
- sidebar з Dashboard як першим route;
- `QStackedWidget` для screen navigation;
- `qt_app.py` як composition root будує `DesktopApplication`, а shell отримує
  лише `DesktopReadWorkflows`;
- typed error/info dialog helpers;
- жодних фінансових dialogs у цьому slice.

### 1.2 Dashboard adapter

Рендерити:

- title, period і reminders;
- utility cards;
- readings/account text;
- calculated/provider amounts;
- status tones;
- selection policy `one_per_service`;
- selection summary;
- quick report/details/action buttons.

На першому tracer Dashboard досягає screen-adapter parity, включно з точними
callback key/payload. Shell handlers для майбутніх slices можуть показувати
явне «ще не реалізовано в Qt preview», але не повинні мовчки змінювати дані
або обходити `DesktopWorkflow`.

### 1.3 Details adapter

Рендерити:

- summary і settlement tables;
- utility tabs;
- readings/calculation tables;
- calculation messages і totals;
- back navigation із відновленням origin screen.

### 1.4 Перший parity harness

Створити спільні framework-neutral cases для:

- empty/non-empty dashboard;
- reminder tones;
- paid/partial/debt/credit statuses;
- one-per-service selection;
- action keys, copy payload і quick-report callback;
- details table roles;
- billed-only calculation message;
- dashboard → details → back navigation.

Cases містять models і очікувані observable outcomes. Вони не містять GTK або
Qt widget helpers. Кожен adapter має власний driver у своєму conformance test.

## Етап 2 — History + Export

Статус: завершено 2026-07-26. History і reporting forms використовують
спільні з GTK observable parity cases; details повертається до history,
clipboard зберігає точний payload, а GTK/Qt export delivery ділить одну
framework-neutral реалізацію нормалізації `.xlsx` та атомарного save.

- history periods, status tones, disabled actions;
- details navigation із history;
- `qt_ui/reporting_forms.py` для quick report та export form;
- quick report preview і точний clipboard payload;
- export range form;
- Qt clipboard і save-file adapter;
- exact copy payload;
- cancel/backend error distinction;
- `.xlsx` normalization та atomic save parity.

## Етап 3 — Period entry

Статус: завершено 2026-07-29. GTK і Qt мають спільні observable form cases;
Qt create/amend submission доходить до `DesktopPeriodWorkflows`, validation
фокусує перше доступне проблемне поле, а dashboard/history refresh
застосовуються один раз. Перед увімкненням запису додано SQLite backup API з
`integrity_check` і restore drill, production path/inode rejection та
process-lifetime writer lock за inode для GTK і Qt.

Перед першим write-enabled Qt workflow:

- preflight створює узгоджену backup-копію через SQLite backup API;
- restore drill доводить, що backup відкривається і відновлюється;
- startup lock/detection не дозволяє GTK і Qt одночасно відкрити одну writable
  DB; документація сама по собі не вважається запобіжником;
- canonical path та inode production DB відхиляються в preview;
- migrations і mutations спочатку проходять на копії production DB.

- dynamic utility groups;
- readonly paid fields;
- complete meter group validation;
- fixed period snapshot;
- field-aware validation focus;
- create/amend modes.

## Етап 4 — Provider amounts + Payments

Статус: завершено 2026-07-29. Billed, payment і payment-cancellation forms
мають спільні з GTK observable cases; raw amounts/reasons та immutable payment
IDs доходять до `DesktopBillingWorkflows`. Dashboard actions `billed`, `pay`,
`skip`, `cancel_skip` і `cancel_payment` підключені end-to-end, validation
фокусує amount/custom/reason, а mutation refresh застосовується один раз.

- billed amount form;
- payment amount choices;
- outstanding/calculated/billed/custom rules;
- skip/cancel skip;
- immutable payment cancellation;
- refresh routing після кожної mutation.

Після цього slice Qt dashboard actions більше не мають preview placeholders.

## Етап 5 — Tariffs + Accounts

Статус: завершено 2026-07-29. Tariff і account screens мають спільні з GTK
observable cases, зберігають exact baseline/raw values і field-aware focus.
Recalculation prompt володіє token resolve/cancel lifecycle, а sidebar routes
підключені до `DesktopSettingsWorkflows`. Balance-adjustment callback уже
передає точний account key, а write dialog лишається явним preview до етапу 6.

- tariff form і recalculation confirmation token lifecycle;
- stale confirmation/error paths;
- account form;
- payment account vs reading account presentation;
- balance-adjustment entrypoints.

## Етап 6 — Balance corrections + Reversals

Статус: завершено 2026-07-29. Credit/debt form, active adjustment history і
окремий immutable reversal dialog мають спільні з GTK observable cases.
Account key, adjustment ID та raw period/amount/reasons доходять до
`DesktopBillingWorkflows`; validation focus і повний refresh set
`accounts → dashboard → history → tariffs → details` оркеструються Qt shell.

- credit/debt adjustment;
- active adjustments;
- full immutable reversal;
- reason validation/focus;
- repeated `skip → reversal → skip` parity.

## Етап 7 — Перемикання runtime

Лише після повного parity:

1. Пройти ручний acceptance checklist на копії реальної локальної БД.
2. Перевірити export, clipboard, dialogs і desktop icon.
3. Зберегти два явні entrypoint: `app.py` для GTK і `qt_app.py` для Qt.
4. Лише тепер дозволити Qt використовувати production DB як стандартний шлях.
5. Застосовувати startup lock/detection до обох entrypoint, щоб вони не писали
   в одну БД одночасно.
6. Оновити desktop entry для Qt, не видаляючи GTK adapter.

GTK і Qt після перемикання лишаються паралельними UI-адаптерами. GTK є
Linux/source-варіантом і контрольним adapter, Qt — основою для пакетованих
кросплатформних збірок.

## Етап 8 — Пакування й доставка

Пакування виконується окремо від UI parity:

1. Додати GitHub Actions matrix із native runners `ubuntu-latest` і
   `windows-latest`; не використовувати крос-компіляцію.
2. Збирати Windows-версію через PyInstaller у режимі `onedir` і публікувати
   portable ZIP, який зберігає `.exe`, Qt DLL, platform plugins і ресурси.
3. Збирати Linux-версію Qt як AppImage.
4. Включати іконку, Qt platform plugins, міграції/ресурси та ліцензійні
   повідомлення до обох артефактів.
5. Перевірити AppImage на чистій Linux-системі без host-залежності від
   `libxcb-cursor0`, яка потрібна XCB plugin під час запуску з source.
6. На кожному runner виконувати packaged smoke test перед upload.
7. Для звичайних комітів публікувати workflow artifacts, а для version tags —
   ті самі перевірені файли в GitHub Release.

GTK окремо не пакується: він запускається з source на Linux за наявності
системних Python/GTK-залежностей. Клонування репозиторію саме по собі не
встановлює ці залежності.

## Після parity — first-run onboarding

Реалізований v1 first-run workflow з’являється лише коли вибраний production
шлях не має directory entry. GTK і Qt показують однаковий framework-neutral
wizard: користувач обирає один або більше з п’яти вбудованих версіонованих
Service Preset (`electricity`, `gas`, `gas_dist`, `water`, `garbage`) і за
бажанням вводить особові рахунки. Для газу вибір автоматично позначає
розподіл, але його можна явно зняти.

v1 матеріалізує каталог, позначає вибрані послуги активними та зберігає їхню
версію походження. Вбудований системний каталог, тарифні компоненти, ставки й
quantity defaults залишаються дозволеними seed data. Він навмисно **не**
створює стартових показників, baseline,
періодів, нарахувань, платежів чи інших фінансових фактів. Після успіху
відкривається звичайна панель; першим кроком користувача є показники за
попередній місяць. Існуючий entry, включно з порожнім або legacy DB, wizard
не змінює й не показує повторно.

Це не є редактором послуг. Custom Service Preset, довільні канали/тарифні
компоненти, effective-dated disable/reactivate та окремий Meter Replacement
event належать до майбутніх доменних розширень. Реактивація має зберігати
історію й останній показник того самого лічильника; заміна лічильника матиме
фізичні регістри без bridging показників.

## Ризики й запобіжники

| Ризик | Запобіжник |
|---|---|
| Qt починає дублювати бізнес-правила | imports review: тільки application contracts/models |
| Qt і GTK розходяться в labels/actions | спільні observable parity cases |
| Shell abstraction створюється завчасно | extraction лише після реального дублювання |
| PySide6 збільшує install size | окремий bootstrap commit і documented requirement |
| Qt preview змінює production DB | canonical path/inode rejection, SQLite backup і restore drill |
| GTK і Qt одночасно пишуть у DB | enforceable startup lock/detection до runtime switch |
| LGPL obligations губляться при пакуванні | notices і distribution/relinkability review у bootstrap |
| Артефакт працює лише на CI runner | packaged smoke test на кожній цільовій ОС |
| PyInstaller one-file ламає Qt plugins або провокує false positives | почати з `onedir` у portable ZIP |
| Headless plugin відсутній у CI/OS | offscreen smoke test до першого screen |
| GTK regression під час Qt роботи | повний GTK gate для кожного slice |
| Незавершений Qt випадково стає default | окремий experimental entrypoint |

## Порядок перших комітів

1. `chore: bootstrap PySide6 adapter`
2. `test: add dashboard parity cases`
3. `feat: add Qt dashboard adapter`
4. `test: add details parity cases`
5. `feat: add Qt details adapter`
6. `feat: wire Qt dashboard details navigation`
7. `docs: record first Qt tracer parity`
# Initial configuration

The preceding v1 section is authoritative: preview never creates or configures
a database, and custom presets, activation lifecycle, and meter replacement
remain future work.
