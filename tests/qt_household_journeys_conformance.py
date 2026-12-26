"""Household journeys through the visible controls of the running Qt application."""
import os
import sys
import unittest
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabBar,
    QWidget,
)
from shiboken6 import isValid

from composition import DesktopApplication
from composition.launch import WorkspaceLaunch
from composition.qt_application import QtDesktop
from qt_ui.bootstrap import create_qt_application
from qt_ui.controls import OverflowMenu
from qt_ui.dialogs import ModalWindow
from qt_ui.form_style import PageTitle
from qt_ui.shell import QtShell
from tests.parity import household_journey_cases as cases
from tests.parity.household_cases import HouseholdWorkspaceFixture
from tests.qt_dialog_helpers import WindowWatch

FINAL_READING_CAPTION = f'{cases.SWITCHED_SERVICE} · Передати показники за 2026-04-15'


class QtJourney(unittest.TestCase):
    """Reaches everything as a user does: by its caption, in the window that takes input, with mouse and keys."""

    now: datetime
    shell: QtShell

    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(['qt-household-journeys-test'])

    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            'XDG_CONFIG_HOME': str(self.root / 'config'),
            'XDG_STATE_HOME': str(self.root / 'state'),
            'XDG_DATA_HOME': str(self.root / 'data'),
        }))
        # kyiv_clock, from which pages, the guide and saved payments take the current time.
        clock = self.enterContext(patch('application.desktop.household_workflow.datetime'))
        clock.now.side_effect = lambda _zone: self.now
        self.enterContext(patch('qt_ui.scrolling.PAGE_TRANSITION_MS', 1))
        # An open list ignores for this long a click that may still belong to the one that opened it.
        self.addCleanup(self.application.setDoubleClickInterval, self.application.doubleClickInterval())
        self.application.setDoubleClickInterval(0)
        WindowWatch(self)

    def run_desktop(self, launch: WorkspaceLaunch, act: Callable[[], None]) -> None:
        """Run the application until act returns, then close its window."""
        failures: list[BaseException] = []
        # The application ends with its last window, so none of another test may be left.
        for window in self.application.topLevelWidgets():
            window.close()

        def perform() -> None:
            try:
                assert isinstance(desktop.window, QtShell)
                self.shell = desktop.window
                self.settle()
                act()
                self.shell.close()
            except BaseException as error:
                failures.append(error)
                self.application.quit()

        desktop = QtDesktop(launch, icon=QIcon)
        # PySide reports an exception of a slot only to this hook.
        with patch.object(sys, 'excepthook', side_effect=lambda _type, error, _trace: failures.append(error)):
            QTimer.singleShot(0, perform)
            code = desktop.run(['app'])
        for failure in failures:
            raise failure
        self.assertEqual(0, code)

    # What the user sees

    def settle(self) -> None:
        """Let the application react and finish the slide between two pages."""
        self.application.processEvents()
        deadline = monotonic() + 5
        while sum(not page.isHidden() for page in self.shell._pages.values()) > 1:
            self.assertLess(monotonic(), deadline, 'The page transition does not end')
            QTest.qWait(1)

    @property
    def window(self) -> QWidget:
        """The window that takes input."""
        return QApplication.activePopupWidget() or QApplication.activeModalWidget() or self.shell

    @property
    def page(self) -> QWidget:
        shown, = (page for page in self.shell._pages.values() if not page.isHidden())
        return shown

    @staticmethod
    def visible(root: QWidget, kind: type, matches: Callable[[Any], bool] = lambda _widget: True) -> list[Any]:
        return [widget for widget in root.findChildren(kind) if widget.isVisible() and matches(widget)]

    def one(self, root: QWidget, kind: type, caption: str) -> Any:
        """The only visible widget with this caption."""
        found = self.visible(root, kind, lambda widget: widget.text() == caption)
        self.assertEqual(1, len(found), f'{len(found)} of {kind.__name__} {caption!r} in:\n{self.text(root)}')
        return found[0]

    def text(self, root: QWidget) -> str:
        return '\n'.join(
            widget.text().replace('\n', ' ') if isinstance(widget, QPushButton) else widget.text()
            for widget in root.findChildren(QWidget)
            if isinstance(widget, (QLabel, QPushButton)) and widget.isVisible()
        )

    def lines(self, root: QWidget) -> list[str]:
        return self.text(root).splitlines()

    def title(self) -> str:
        title, = self.visible(self.page, PageTitle)
        return title.accessibleName() or title.text()

    def group(self, root: QWidget, title: str, *, role: str = 'card-title') -> QWidget:
        """The card or section below this title."""
        found = self.visible(root, QLabel, lambda label: label.text() == title and label.property('role') == role)
        self.assertEqual(1, len(found), f'{len(found)} titles {title!r} in:\n{self.text(root)}')
        holder = found[0].parentWidget()
        while role == 'card-title' and holder.property('role') != 'card':
            holder = holder.parentWidget()
        return holder

    def card(self, title: str) -> QWidget:
        return self.group(self.page, title)

    def dialog(self, title: str) -> QWidget:
        window = self.window
        self.assertIsInstance(window, ModalWindow)
        self.assertEqual(title, window.windowTitle())
        return window

    def field(self, caption: str, root: QWidget | None = None) -> Any:
        return self.one(root or self.window, QLabel, caption).buddy()

    def options(self, choice: QComboBox) -> list[str]:
        return [choice.itemText(index) for index in range(choice.count())]

    def assert_enabled(self, caption: str, enabled: bool, root: QWidget | None = None) -> None:
        self.assertEqual(enabled, self.one(root or self.window, QPushButton, caption).isEnabled(), caption)

    # What the user does

    def reach(self, control: QWidget) -> None:
        """Scroll to the control and make sure that the pointer meets it there."""
        self.assertIs(control.window(), self.window, 'Another window takes the input')
        self.assertTrue(control.isEnabled(), f'Disabled: {control}')
        deadline = monotonic() + 5
        while not self._is_met(control):
            # Changed content takes its place, and extends the scrolled range, only after a while.
            self.assertLess(monotonic(), deadline, f'Covered or outside the window: {control}')
            area = control.parentWidget()
            while area is not None:
                if isinstance(area, QScrollArea):
                    area.ensureWidgetVisible(control)
                area = area.parentWidget()
            QTest.qWait(1)

    def _is_met(self, control: QWidget) -> bool:
        met = self.window.childAt(control.mapTo(self.window, control.rect().center()))
        return met is not None and (met is control or control.isAncestorOf(met))

    def click(self, control: QWidget) -> None:
        self.reach(control)
        QTest.mouseClick(control, Qt.MouseButton.LeftButton)
        self.settle()

    def press(self, caption: str, root: QWidget | None = None) -> None:
        self.click(self.one(root or self.window, QPushButton, caption))

    def choose_command(self, caption: str, root: QWidget) -> None:
        """Take a command from the menu of a card or of the page heading."""
        menu, = self.visible(root, OverflowMenu)
        self.click(menu)
        item, = self.visible(self.window, QPushButton, lambda item: item.text().replace('\n', ' ') == caption)
        self.click(item)

    def submit(self, caption: str) -> None:
        """Press the command that completes a form, which then closes."""
        window = self.window
        self.assertIsInstance(window, ModalWindow)
        self.press(caption)
        self.assertIs(self.shell, self.window, f'Still open:\n{self.text(self.window)}')

    def type(self, caption: str, value: str, root: QWidget | None = None) -> None:
        """Replace the value of a field and leave it."""
        field = self.field(caption, root)
        self.click(field)
        self.assertTrue(field.hasFocus())
        QTest.keyClick(field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        for character in value:
            QTest.sendKeyEvent(QTest.KeyAction.Click, field, Qt.Key.Key_unknown, character, Qt.KeyboardModifier.NoModifier)
        QTest.keyClick(field, Qt.Key.Key_Tab)
        self.settle()
        shown = field.lineEdit().text() if isinstance(field, QSpinBox) else field.text()
        self.assertEqual(value, shown)

    def choose(self, caption: str, option: str, root: QWidget | None = None) -> None:
        self.choose_in(self.field(caption, root), option)

    def choose_in(self, choice: QComboBox, option: str) -> None:
        self.assertEqual(1, self.options(choice).count(option), f'{option!r} in {self.options(choice)}')
        self.reach(choice)
        QTest.mouseClick(choice, Qt.MouseButton.LeftButton)
        self.application.processEvents()
        view = choice.view()
        self.assertTrue(view.isVisible())
        index = choice.model().index(choice.findText(option), 0)
        self.assertTrue(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        view.scrollTo(index)
        target = view.visualRect(index).center()
        QTest.mouseMove(view.viewport(), target)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=target)
        self.settle()
        self.assertFalse(isValid(view) and view.isVisible())

    def open_tab(self, caption: str, occurrence: int = 0) -> None:
        bar, index = [
            (bar, index) for bar in self.visible(self.page, QTabBar) for index in range(bar.count())
            if bar.tabText(index) == caption
        ][occurrence]
        self.reach(bar)
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
        self.settle()
        self.assertEqual(index, bar.currentIndex())

    def tab_texts(self, caption: str) -> list[str]:
        """The text of the page with each tab of this caption open."""
        count = sum(bar.tabText(index) == caption for bar in self.visible(self.page, QTabBar)
                    for index in range(bar.count()))
        texts = []
        for occurrence in range(count):
            self.open_tab(caption, occurrence)
            texts.append(self.text(self.page))
        return texts

    def open_route(self, caption: str, title: str) -> None:
        button, = (button for button in self.shell.sidebar.values() if button.text() == caption)
        self.click(button)
        self.assertEqual(title, self.title())
        self.assertTrue(button.property('active'))


class FirstHouseholdJourneyTests(QtJourney):
    """From a missing database to the first payment."""

    def test_first_household_from_missing_database_to_readings_and_payment(self):
        self.now = datetime(2026, 2, 21)
        self.database = self.root / 'first-billing.sqlite'
        self.assertFalse(self.database.exists())

        def first_run() -> None:
            self.assertTrue(self.database.is_file())
            self.create_household()
            self.fill_catalogue()
            self.visit_guide_targets()
            self.create_accounts()
            self.install_meters()
            self.offer_the_same_service_twice()
            self.connect_services()
            self.now = datetime(2026, 3, 21)
            self.enter_first_readings()
            self.pay_everything()
            self.add_second_household()
            self.replace_meter()

        self.run_desktop(WorkspaceLaunch(database=self.database, standalone=True), first_run)
        self.run_desktop(WorkspaceLaunch(database=self.database, standalone=True), self.find_everything_again)

    # What the user sees

    @property
    def selector(self) -> QComboBox:
        selector, = self.visible(self.shell, QComboBox, lambda box: box.property('role') == 'workspace-selector')
        return selector

    def assert_progress(self, expected: str) -> None:
        self.assertEqual('Початок роботи', self.title())
        label, = self.visible(self.page, QLabel, lambda label: label.property('role') == 'progress')
        self.assertEqual(expected, label.text())

    def assert_step(self, title: str, status: str) -> None:
        self.assertIn(status, self.lines(self.card(title)))

    def assert_dashboard(self, unpaid: Collection[str]) -> None:
        """Each service shows its amount, and offers the payment until it is paid."""
        self.assertEqual('Поточний стан на Лютий 2026', self.title())
        for title, amount in cases.AMOUNTS_DUE.items():
            card = self.card(title)
            shown = self.lines(card)
            self.assertIn(f'{amount} грн', shown)
            self.assertIn('Рахунок не сплачено' if title in unpaid else 'Рахунок сплачено', shown)
            self.assertEqual(['Сплатити'] if title in unpaid else [],
                             [button.text() for button in self.visible(card, QPushButton) if button.text() == 'Сплатити'])

    def assert_balances(self, balances: Mapping[str, str]) -> None:
        self.open_route('Послуги оселі', 'Послуги оселі')
        for title, provider, _, _, _ in cases.CATALOGUE:
            self.assertIn(f'{provider} · {balances[title]}', self.lines(self.card(title)))

    # Steps

    def create_household(self) -> None:
        self.assertEqual('Початок роботи', self.title())
        self.assertIn('Створіть першу оселю, щоб налаштувати послуги й вести нарахування.', self.lines(self.page))
        for caption in ('Показники', 'Лічильники', 'Послуги оселі'):
            self.assert_enabled(caption, False)
        self.press('Створити оселю', self.page)
        self.dialog('Нова оселя')
        self.type('Назва оселі', 'Перша оселя')
        self.submit('Додати оселю')
        self.assertEqual('Перша оселя', self.selector.currentText())
        for caption in ('Показники', 'Лічильники', 'Послуги оселі'):
            self.assert_enabled(caption, True, self.shell.sidebar['dashboard'].parentWidget())
        self.assert_progress('Виконано 1 з 5')

    def fill_catalogue(self) -> None:
        self.press('Додати через каталог', self.page)
        self.assertEqual('Послуги', self.title())
        self.assertIn('Послуг ще немає.', self.lines(self.page))
        for title, provider, tariff, _, components in cases.CATALOGUE:
            self.press('Додати послугу', self.page)
            self.dialog('Нова послуга')
            self.type('Назва послуги', title)
            self.type('Назва нового постачальника', provider)
            self.assert_enabled('Створити послугу', False)
            self.press('Додати')
            self.submit('Створити послугу')
            self.assertIn(provider, self.lines(self.card(title)))
            if tariff is None:
                continue
            self.choose_command('Додати тариф', self.card(title))
            self.create_tariff(tariff, components)
            self.assertEqual(f'Тарифи > {tariff}', self.title())
            for component, unit, price in components:
                self.assertIn(f'Чинна ціна: {price} грн/{unit or "місяць"}', self.lines(self.card(component)))
            self.open_tab('Послуги')

    def create_tariff(self, tariff: str, components: Sequence[tuple[str, str, str]]) -> None:
        window = self.dialog('Новий тариф')
        self.type('Назва тарифу', tariff)
        self.type('Дата застосування (РРРР-ММ-ДД)', f'{cases.BILLED_MONTH}-01')
        self.type('Кількість складових', str(len(components)))
        for index, (component, unit, price) in enumerate(components, 1):
            section = self.group(window, f'Складова {index}', role='section-title')
            self.type('Назва складової', component, section)
            if unit:
                has_own_meter = unit == 'м³'
                self.choose('Спосіб розрахунку', 'За лічильником', section)
                self.type('Одиниця вимірювання', unit, section)
                self.type('Назва регістра', component, section)
                self.type('Група лічильника', str(index) if has_own_meter else '1', section)
                self.type('Номер зони', '1' if has_own_meter else cases.ELECTRICITY_ZONES[component], section)
            self.type('Ціна, грн за одиницю' if unit else 'Ціна, грн/місяць', price, section)
        self.submit('Створити тариф')

    def visit_guide_targets(self) -> None:
        self.open_route('Початок роботи', 'Початок роботи')
        self.assert_progress('Виконано 3 з 5')
        self.press('Постачальники', self.page)
        self.assertEqual('Постачальники', self.title())
        for title, provider, _, _, _ in cases.CATALOGUE:
            self.assertIn(f'Послуга: {title}', self.lines(self.card(provider)))
        self.open_route('Початок роботи', 'Початок роботи')
        self.press('Тарифи', self.page)
        self.assertEqual('Тарифи', self.title())
        for title, provider, tariff, _, _ in cases.CATALOGUE:
            if tariff is not None:
                self.assertIn(f'{provider} · {title}', self.lines(self.card(tariff)))

    def create_accounts(self) -> None:
        self.open_route('Початок роботи', 'Початок роботи')
        self.press('Послуги оселі', self.page)
        self.assertEqual('Послуги оселі', self.title())
        self.assertIn('Підключень ще немає', self.lines(self.page))
        self.press('Усі рахунки', self.page)
        self.assertEqual('Послуги оселі > Рахунки оселі', self.title())
        for number, (title, provider, _, _, _) in enumerate(cases.CATALOGUE, 1):
            self.press('Новий особовий рахунок', self.page)
            self.dialog('Особовий рахунок постачальника')
            self.choose('Постачальник', provider)
            self.type('Номер', f'TEST-{number}')
            self.submit('Створити')
            self.press('Новий фінансовий рахунок', self.page)
            self.dialog('Фінансовий рахунок')
            self.type('Назва', cases.account_title(title))
            self.choose('Особовий рахунок', f'{provider} · № TEST-{number}')
            self.submit('Створити')
            self.assertIn(f'{cases.account_title(title)} · {provider} · № TEST-{number}', self.lines(self.page))

    def install_meter(
        self, name: str, service: str, openings: Sequence[str], month: str = cases.BILLED_MONTH,
    ) -> None:
        self.press('Додати лічильник', self.page)
        self.dialog('Додати лічильник')
        self.type('Назва лічильника', name)
        self.choose('Послуга', self.catalogue_choice(service))
        self.type('Кількість зон', str(len(openings)))
        self.type('Місяць початку обліку РРРР-ММ', month)
        for zone, opening in enumerate(openings, 1):
            self.type(f'Початковий показник зони {zone}', opening)
        self.submit('Додати лічильник')
        self.assertEqual('Лічильники оселі', self.title())
        shown = self.lines(self.card(name))
        self.assertIn(f'Показники за {month}', shown)
        for zone, opening in enumerate(openings, 1):
            self.assertIn(f'Зона {zone}: {opening}', shown)

    def catalogue_choice(self, service: str) -> str:
        """The caption of a catalogue service; two of the same name get numbers in the order of their identities."""
        choice = self.field('Послуга')
        return choice.itemText(choice.index_of(self.catalogue[service]))

    def install_meters(self) -> None:
        self.catalogue = {row.title: row.catalog_service_id for row in self.shell.workflows.list_catalog_services()}
        self.open_route('Початок роботи', 'Початок роботи')
        self.press('Лічильники', self.page)
        self.assertEqual('Лічильники оселі', self.title())
        for name, unit, zones in cases.METERS:
            self.install_meter(name, 'Вода' if unit == 'м³' else 'Електрика', [opening for _, opening, _ in zones])
        self.choose_command('Редагувати', self.card('Тризонний лічильник'))
        self.dialog('Редагувати лічильник')
        self.type('Серійний номер (необов’язково)', 'E-123')
        self.submit('Зберегти')
        self.assertIn('Серійний номер: E-123', self.lines(self.card('Тризонний лічильник')))

    def offer_the_same_service_twice(self) -> None:
        """Another service of the same name, and two meters which the water tariff must not get."""
        self.open_route('Послуги й тарифи', 'Тарифи')
        self.open_tab('Послуги')
        self.press('Додати послугу', self.page)
        self.dialog('Нова послуга')
        self.type('Назва послуги', 'Вода')
        self.assert_enabled('Створити послугу', False)
        self.click(self.field('Водоканал'))
        self.submit('Створити послугу')
        self.assertEqual(2, self.lines(self.page).count('Вода'))
        self.catalogue['Інша вода'], = (
            row.catalog_service_id for row in self.shell.workflows.list_catalog_services()
            if row.catalog_service_id not in self.catalogue.values()
        )
        self.open_route('Лічильники', 'Лічильники оселі')
        self.install_meter('Лічильник іншої послуги', 'Інша вода', ['100'])
        self.install_meter('Двозонний лічильник', 'Вода', ['100', '100'])

    def connect_services(self) -> None:
        self.open_route('Послуги оселі', 'Послуги оселі')
        numbers = {case[0]: number for number, case in enumerate(cases.CATALOGUE, 1)}
        for title, provider, tariff, method, _ in reversed(cases.CATALOGUE):
            self.press('Додати послугу', self.page)
            self.dialog('Підключення послуги з каталогу')
            self.type('Перший місяць РРРР-ММ', cases.BILLED_MONTH)
            self.choose('Послуга', self.catalogue_choice(title))
            self.choose('Постачальник', provider)
            self.choose('Спосіб нарахування', {
                'metered': 'За показниками', 'fixed': 'Фіксований тариф',
                'monthly_amount': 'Щомісячна сума від постачальника',
            }[method])
            self.choose('Рахунок оплати', f'{cases.account_title(title)} · TEST-{numbers[title]}')
            if tariff is not None:
                self.choose('Тариф', tariff)
            meters = {
                'Вода': {'Лічильник · група 1': 'Холодний водомір', 'Лічильник · група 2': 'Гарячий водомір'},
                'Електрика': {'Лічильник': 'Тризонний лічильник'},
            }.get(title, {})
            for caption, meter in meters.items():
                self.assert_enabled('Підключити', False)
                self.assertCountEqual(['Оберіть лічильник', *meters.values()], self.options(self.field(caption)))
                self.choose(caption, meter)
            self.submit('Підключити')
            self.assertEqual('Послуги оселі', self.title())
            self.assertIn(f'{provider} · Баланс 0,00 грн', self.lines(self.card(title)))
            if not meters:
                self.open_route('Початок роботи', 'Початок роботи')
                self.assert_progress('Виконано 4 з 5' if method == 'monthly_amount' else 'Виконано 5 з 6')
                self.open_route('Послуги оселі', 'Послуги оселі')

    def enter_first_readings(self) -> None:
        workflows = self.shell.workflows
        self.open_route('Початок роботи', 'Початок роботи')
        self.assert_progress('Виконано 6 з 7')
        self.assert_step('Внесіть перші нарахування', 'Ще не виконано')
        self.press('Відкрити форму періоду', self.page)
        window = self.dialog('Зареєструвати показники')
        self.assertEqual(cases.BILLED_MONTH, self.field('Період (РРРР-ММ):').text())
        for name, unit, zones in cases.METERS:
            for zone, _, reading in zones:
                caption = f'{zone} ({unit}):'
                if len(zones) == 1:
                    # Meters that share a tariff are named and numbered.
                    caption, = (line for line in self.lines(window) if line.startswith(name) and line.endswith(caption))
                self.type(caption, reading)
        self.type('Сума від постачальника (грн):', cases.HEATING_AMOUNT)
        self.submit('Зберегти')
        self.assert_progress('Виконано 7 з 7')
        self.assert_step('Внесіть перші нарахування', '✓ Виконано')
        context = workflows.context
        assert context is not None and context.household_id is not None
        cases.assert_first_charges(
            self, self.database, context.household_id, cases.reading_sources(workflows.meter_installations(context)),
        )
        self.open_route('Лічильники', 'Лічильники оселі')
        for name, _, zones in cases.METERS:
            shown = self.lines(self.card(name))
            for number, (_, _, reading) in enumerate(zones, 1):
                self.assertIn(f'Зона {number}: {reading}', shown)
        self.assert_balances({title: f'Борг {amount} грн' for title, amount in cases.AMOUNTS_DUE.items()})

    def pay_everything(self) -> None:
        workflows = self.shell.workflows
        self.open_route('Панель', 'Поточний стан на Лютий 2026')
        unpaid = list(cases.AMOUNTS_DUE)
        self.assert_dashboard(unpaid)
        for title, amount in cases.AMOUNTS_DUE.items():
            self.press('Сплатити', self.card(title))
            window = self.dialog(f'Сплатити — {title}')
            chosen, = self.visible(window, QRadioButton, QRadioButton.isChecked)
            self.assertEqual(f'Залишок боргу за рахунком: {amount} грн', chosen.text())
            self.submit('Підтвердити оплату')
            unpaid.remove(title)
            self.assert_dashboard(unpaid)
        household, = workflows.list_households()
        cases.assert_first_payments(
            self, self.database, household.household_id,
            {account.title: account.account_id for account in workflows.list_accounts()}, '2026-03-21',
        )
        self.open_route('Історія', 'Історія платежів та показників')
        month = self.card('Лютий 2026')
        self.assertIn('Сплачено: 839.53 грн', self.lines(month))
        self.assertEqual(['Детально'], [button.text() for button in self.visible(month, QPushButton)])
        self.assert_balances(dict.fromkeys(cases.AMOUNTS_DUE, 'Баланс 0,00 грн'))

    def add_second_household(self) -> None:
        self.open_route('Початок роботи', 'Початок роботи')
        self.press('Керування оселями', self.page)
        self.assertEqual('Керування оселями', self.title())
        self.assert_enabled('Показники', False)
        self.press('Додати оселю', self.page)
        self.dialog('Нова оселя')
        self.type('Назва оселі', 'Друга оселя')
        self.submit('Додати оселю')
        for name in ('Перша оселя', 'Друга оселя'):
            self.assertIn('Активна оселя', self.lines(self.card(name)))
        self.choose_in(self.selector, 'Друга оселя')
        self.assert_progress('Виконано 3 з 5')
        self.assert_enabled('Показники', True)
        self.choose_in(self.selector, 'Перша оселя')
        self.assertEqual('Перша оселя', self.selector.currentText())
        self.assert_dashboard(())

    def replace_meter(self) -> None:
        self.open_route('Лічильники', 'Лічильники оселі')
        self.choose_command('Зняти лічильник', self.card('Гарячий водомір'))
        self.dialog('Зняти лічильник')
        self.type('Місяць завершення обліку РРРР-ММ', '2026-03')
        self.type('Кінцевий показник · Зона 1', '999')
        self.submit('Зняти лічильник')
        self.assertIn('Зона 1: 999', self.lines(self.card('Гарячий водомір')))
        self.open_tab('Встановлені')
        self.assertNotIn('Гарячий водомір', self.lines(self.page))
        self.open_route('Початок роботи', 'Початок роботи')
        self.assert_progress('Виконано 6 з 7')
        self.assert_step('Встановіть лічильники', 'Ще не виконано')
        self.open_route('Лічильники', 'Лічильники оселі')
        self.install_meter('Запасний водомір', 'Вода', ['0'], month='2026-03')
        self.open_route('Початок роботи', 'Початок роботи')
        self.assert_progress('Виконано 7 з 7')
        self.assert_step('Встановіть лічильники', '✓ Виконано')

    def find_everything_again(self) -> None:
        self.assertEqual('Перша оселя', self.selector.currentText())
        self.assert_dashboard(())
        self.open_route('Початок роботи', 'Початок роботи')
        self.assert_progress('Виконано 7 з 7')
        self.open_route('Панель', 'Поточний стан на Лютий 2026')


class ProviderSwitchJourneyTests(QtJourney, HouseholdWorkspaceFixture):
    """A service moves to another provider and back while another one shares its meter."""

    def test_dated_provider_switch_uses_one_handoff_and_two_accounts(self):
        self.now = datetime(2026, 2, 15)
        context = self.workflow.context
        assert context is not None
        switch = cases.create_provider_switch(self.workflow, context)

        def act() -> None:
            self.install_shared_meter()
            retiring, shared = (cases.connect_to_old_provider(self.workflow, context, switch, title)
                                for title in (cases.SWITCHED_SERVICE, cases.SHARING_SERVICE))
            self.open_route('Послуги оселі', 'Послуги оселі')
            self.assertIn(f'{cases.OLD_PROVIDER} · Баланс 0,00 грн · Спільний рахунок', self.service_card())
            self.hand_over_to_new_provider()
            february = {retiring: (switch.accounts[switch.old], cases.RETIRING_USE)}
            self.assert_uses('2026-02', february)
            successor, = (row.service_id for row in self.workflow.list_services()
                          if row.title == cases.SWITCHED_SERVICE and row.service_id != retiring)

            self.now = datetime(2026, 3, 1)
            self.enter_february_readings()
            self.assert_uses('2026-02', february | {
                successor: (switch.accounts[switch.new], cases.SUCCESSOR_USE),
                shared: (switch.accounts[switch.old], cases.SHARED_USE),
            })
            self.assert_february_shown()

            self.now = datetime(2026, 4, 14)
            self.schedule_return_to_old_provider()
            self.assertEqual(('2026-02', '2026-01'), self.periods.list_periods(self.a))
            self.now = datetime(2026, 4, 15)
            self.enter_final_reading()
            self.assert_uses('2026-04', {successor: (switch.accounts[switch.new], cases.FINAL_USE)})

        self.run_desktop(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)), act)

    def assert_uses(self, month: str, expected: Mapping[str, tuple[str, Decimal]]) -> None:
        """The stored account and quantity of each service that uses the shared meter."""
        self.assertEqual(expected, {
            charge.service_id: (charge.account_id, charge.lines[0].quantity)
            for charge in self.periods.read(self.a, month).charges
            if charge.service_id != self.services[self.a].service_id
        })

    def service_card(self) -> list[str]:
        return self.lines(self.card(cases.SWITCHED_SERVICE))

    def install_shared_meter(self) -> None:
        self.open_route('Лічильники', 'Лічильники оселі')
        self.press('Додати лічильник', self.page)
        self.dialog('Додати лічильник')
        self.type('Назва лічильника', cases.SWITCHED_METER)
        self.choose('Послуга', cases.SWITCHED_CATALOGUE_SERVICE)
        self.type('Місяць початку обліку РРРР-ММ', '2026-02')
        self.type('Початковий показник зони 1', cases.OPENING)
        self.submit('Додати лічильник')
        self.assertIn(f'Зона 1: {cases.OPENING}', self.lines(self.card(cases.SWITCHED_METER)))

    def request_switch(self, provider: str, plan: str, day: str) -> None:
        """Fill the form of the open service up to the confirmation of the transfer."""
        self.choose_command('Змінити постачальника', self.card('Налаштування послуги'))
        self.dialog('Змінити постачальника')
        self.type('Перший місяць РРРР-ММ', day[:7])
        self.assert_enabled('Зберегти зміну постачальника', False)
        self.choose('Постачальник', provider)
        self.choose('Рахунок оплати', f'{plan} · {plan}')
        self.choose('Тариф', plan)
        self.choose('Лічильник', cases.SWITCHED_METER)
        self.type('Дата зміни РРРР-ММ-ДД (необов’язково)', day)
        self.press('Зберегти зміну постачальника')
        self.dialog('Передача показників новому постачальнику')

    def hand_over_to_new_provider(self) -> None:
        self.press('Детально', self.card(cases.SWITCHED_SERVICE))
        self.assertEqual(f'Послуги оселі > {cases.SWITCHED_SERVICE}', self.title())
        self.request_switch(cases.NEW_PROVIDER, 'new', '2026-02-15')
        shown = self.lines(self.window)
        self.assertIn(f'До 2026-02-14 включно · old · {cases.OLD_PROVIDER} · № old', shown)
        self.assertIn(f'З 2026-02-15 · new · {cases.NEW_PROVIDER} · № new', shown)
        reading = f'{cases.SWITCHED_METER} · Обсяг (м³)'
        self.type(reading, 'помилка')
        self.press('Підтвердити передачу')
        self.dialog('Передача показників новому постачальнику')
        self.assertIn('Вкажіть числові показники для всіх зон.', self.lines(self.window))
        self.assertEqual('помилка', self.field(reading).text())
        self.assertEqual(('2026-01',), self.periods.list_periods(self.a))

        # Back in the first form nothing is lost, and it leads to a new confirmation.
        self.press('Назад')
        self.dialog('Змінити постачальника')
        self.assertEqual(cases.NEW_PROVIDER, self.field('Постачальник').currentText())
        self.assertEqual('2026-02-15', self.field('Дата зміни РРРР-ММ-ДД (необов’язково)').text())
        self.press('Зберегти зміну постачальника')
        self.dialog('Передача показників новому постачальнику')
        self.type(reading, cases.TRANSFER_READING)
        self.submit('Підтвердити передачу')

        self.assertEqual(f'Послуги оселі > {cases.SWITCHED_SERVICE}', self.title())
        self.assertIn(f'new · {cases.NEW_PROVIDER} · № new', self.lines(self.card('Поточний платіжний рахунок')))
        self.assertIn('Постачання з 2026-02-15', self.lines(self.card('Налаштування послуги')))
        self.press('← Назад', self.page)
        self.assertEqual('Послуги оселі', self.title())
        self.assertIn(f'{cases.NEW_PROVIDER} · Баланс 0,00 грн', self.service_card())
        self.assertIn(f'{cases.OLD_PROVIDER} · Борг 100.00 грн · Спільний рахунок',
                      self.lines(self.card(cases.SHARING_SERVICE)))

    def enter_february_readings(self) -> None:
        self.press('Показники')
        window = self.dialog('Зареєструвати показники')
        self.assertNotIn('Дата зміни', self.text(window))
        self.assertEqual('2026-02', self.field('Період (РРРР-ММ):').text())
        for caption in ('Вода (м³):', 'Обсяг (м³):'):
            self.type(caption, cases.FEBRUARY_READING)
        self.submit('Зберегти')
        self.assertIn(f'{cases.NEW_PROVIDER} · Борг 60.00 грн', self.service_card())

    def assert_february_shown(self) -> None:
        self.open_route('Історія', 'Історія платежів та показників')
        month = self.card('Лютий 2026')
        offered = [button.text() for button in self.visible(month, QPushButton)]
        for title, account in ((cases.SWITCHED_SERVICE, 'old'), (cases.SWITCHED_SERVICE, 'new'),
                               (cases.SHARING_SERVICE, 'old')):
            self.assertIn(f'Сплатити · {title} · {account} · {account}', offered)
        self.press('Детально', month)
        self.assertEqual('Історія > Деталі рахунків: Лютий 2026', self.title())
        tabs = self.tab_texts(cases.SWITCHED_SERVICE)
        self.assertEqual(2, len(tabs))
        for account, supply, amount in (('old', '2026-02-01 — 2026-02-14', '100.00 грн'),
                                        ('new', '2026-02-15 — 2026-02-28', '60.00 грн')):
            text, = (text for text in tabs if f'Платіжний особовий рахунок: {account}' in text)
            self.assertIn(supply, text)
            self.assertIn(amount, text)
        self.press('← Назад', self.page)
        self.assertEqual('Історія платежів та показників', self.title())

    def schedule_return_to_old_provider(self) -> None:
        self.open_route('Послуги оселі', 'Послуги оселі')
        self.press('Детально', self.card(cases.SWITCHED_SERVICE))
        self.request_switch(cases.OLD_PROVIDER, 'old', '2026-04-15')
        self.assertIn('Показники можна буде внести з дати зміни постачальника.', self.lines(self.window))
        self.assertEqual([], self.visible(self.window, QLineEdit))
        self.submit('Запланувати зміну')
        self.assertIn('Постачання до 2026-04-14 включно', self.lines(self.card('Налаштування послуги')))
        self.press('← Назад', self.page)
        self.assertIn(f'{cases.NEW_PROVIDER} · Борг 60.00 грн', self.service_card())
        self.assertNotIn(FINAL_READING_CAPTION, self.lines(self.page))

    def enter_final_reading(self) -> None:
        self.open_route('Послуги оселі', 'Послуги оселі')
        self.assertIn(f'{cases.OLD_PROVIDER} · Борг 260.00 грн · Спільний рахунок', self.service_card())
        self.press(FINAL_READING_CAPTION, self.page)
        self.dialog('Кінцеві показники')
        self.assertEqual('2026-04-15', self.field('Дата завершення РРРР-ММ-ДД').text())
        self.assert_enabled('Підтвердити завершення', False)
        self.press('Перевірити')
        self.type(f'{cases.SWITCHED_METER} · Обсяг (м³)', cases.FINAL_READING)
        self.submit('Підтвердити завершення')
        self.assertEqual('Послуги оселі', self.title())
        self.assertNotIn(FINAL_READING_CAPTION, self.lines(self.page))
        self.open_route('Панель', 'Поточний стан на Квітень 2026')
        self.assertIn('60.00 грн', self.service_card())
        self.assertIn('Рахунок не сплачено', self.service_card())
        self.assert_enabled('Сплатити', True, self.card(cases.SWITCHED_SERVICE))
