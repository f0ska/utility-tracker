"""Assemble the Qt main window and render the shared window state in it."""
from collections.abc import Callable, Iterable
from functools import partial

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

import app_logging
from application.desktop.contract import (
    DashboardScreen,
    DesktopWorkflowError,
    DetailsScreen,
)
from application.desktop.interfaces import DesktopWorkflows
from presentation.command_errors import command_error_message
from presentation.navigation import (
    CATALOGUE,
    DASHBOARD,
    DETAILS,
    GETTING_STARTED,
    HIDE_BANNER_CAPTION,
    HISTORY,
    LOG_BANNER_REFRESH_SECONDS,
    MANAGEMENT,
    METERS,
    OPEN_LOG_CAPTION,
    READINGS_CAPTION,
    SERVICE_ACCOUNT,
    SERVICES,
    SETTINGS,
    SIDEBAR_ROUTES,
    ShellNavigation,
)
from presentation.settings.screen import SettingsServices
from presentation.sidebar_icons import ADD_ICON, WARNING_ICON
from presentation.updates import UpdateCommand
from qt_ui.controls import ElidedLabel, GlyphLabel, IconButton, LogoLabel, TextLabel
from qt_ui.dashboard import QtDashboard
from qt_ui.details import QtDetails
from qt_ui.dialogs import show_acknowledgement
from qt_ui.effects import QtShellEffects
from qt_ui.entry_forms import QtEntryForms, ShellEffects
from qt_ui.form_style import PAGE_MARGIN
from qt_ui.history import QtHistory
from qt_ui.scrolling import PageStack
from qt_ui.sidebar_icons import SidebarButton
from qt_ui.views import (
    QtPage,
    QtPageForm,
    QtPageTabs,
    QtSelectorView,
    drop_focus,
)


def _banner(
    name: str, leading: Iterable[QWidget], label: QLabel, role: str,
    commands: Iterable[tuple[str, str, Callable[[], None]]],
) -> QWidget:
    """Build a hidden full-width message above the page heading; its commands end the row."""
    banner = QWidget()
    outer = QVBoxLayout(banner)
    outer.setContentsMargins(16, 8, 16, 0)
    frame = QFrame()
    frame.setObjectName(name)
    outer.addWidget(frame)
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(8, 4, 8, 4)
    layout.setSpacing(10)
    for widget in leading:
        layout.addWidget(widget)
    layout.addWidget(label, 1)
    for command_name, caption, command in commands:
        button = QPushButton(caption)
        button.setObjectName(command_name)
        button.setProperty("role", role)
        button.clicked.connect(lambda _checked=False, run=command: run())
        layout.addWidget(button)
    banner.hide()
    return banner


class QtShell(ShellNavigation, QMainWindow):
    """Qt pages, forms and effects behind the shared navigation."""

    application_log = app_logging

    def __init__(
        self, workflows: DesktopWorkflows, effects: ShellEffects | None = None, *, catalogue_only: bool = False,
        settings: SettingsServices | None = None,
    ):
        super().__init__()
        self.workflows = workflows
        self.effects = effects or QtShellEffects(self.show_success_dialog, self.show_error_dialog)
        self._initialize_shell_navigation()
        self.entry_forms = QtEntryForms(self, self.effects, **self._entry_form_effects())
        self.setWindowTitle("UtilityTracker")
        self.setMinimumSize(1024, 700)
        self.resize(1200, 800)
        self._focus_before_block: QWidget | None = None

        self._stack = PageStack()
        self._pages: dict[str, QWidget] = {}
        self._build_pages(catalogue_only=catalogue_only, services=settings)

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        content.addWidget(self._build_log_banner())
        content.addWidget(self._build_update_strip())
        content.addWidget(self._stack, 1)
        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())
        layout.addLayout(content, 1)
        self.setCentralWidget(root)

        self._start_shell_navigation()
        # The first Tab reaches the first command; none shows a focus ring before that.
        root.setFocus()
        timer = QTimer(self)
        timer.timeout.connect(self.refresh_log_banner)
        timer.start(LOG_BANNER_REFRESH_SECONDS * 1000)

    # Assembly

    def _build_pages(self, *, catalogue_only: bool, services: SettingsServices | None) -> None:
        self.dashboard = QtDashboard(self.workflows, self)
        self.history = QtHistory(self.workflows, self)
        self.details = QtDetails(self)
        self._selector_view = QtSelectorView()
        management, meters, household_services, account, guide = QtPage(), QtPage(), QtPage(), QtPage(), QtPage()
        catalogue = QtPageTabs()
        settings = None if services is None else QtPageForm()
        self._create_screens(
            self._selector_view, management=management, meters=meters, services=household_services, account=account,
            catalogue=catalogue, guide=guide, catalogue_only=catalogue_only,
            settings=None if settings is None or services is None else (settings, services),
        )

        dashboard_page = QWidget()
        dashboard_layout = QVBoxLayout(dashboard_page)
        dashboard_layout.setContentsMargins(0, 0, 0, 0)
        dashboard_layout.setSpacing(0)
        self._dashboard_prompt = QFrame()
        prompt_layout = QVBoxLayout(self._dashboard_prompt)
        prompt_layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, 0)
        self._dashboard_prompt_label = QLabel()
        self._dashboard_prompt_label.setProperty("role", "prompt")
        self._dashboard_prompt_label.setWordWrap(True)
        prompt_layout.addWidget(self._dashboard_prompt_label)
        prompt_layout.addStretch(1)
        self._dashboard_prompt.hide()
        dashboard_layout.addWidget(self._dashboard_prompt)
        dashboard_layout.addWidget(self.dashboard.widget, 1)

        # Pages slide in the direction of this order.
        for route, page in (
            (DASHBOARD, dashboard_page),
            (GETTING_STARTED, guide.widget),
            (HISTORY, self.history.widget),
            (SERVICE_ACCOUNT, account.widget),
            (METERS, meters.widget),
            (DETAILS, self.details.widget),
            (SERVICES, household_services.widget),
            (CATALOGUE, catalogue.widget),
            (SETTINGS, None if settings is None else settings.widget),
            (MANAGEMENT, management.widget),
        ):
            if page is not None:
                self._pages[route] = page
                self._stack.addWidget(page)

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        sidebar.setFixedWidth(224)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 12, 13, 12)
        layout.setSpacing(0)
        layout.addSpacing(9)
        layout.addWidget(LogoLabel(168), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(30)

        self.sidebar: dict[str, SidebarButton] = {}
        shown = [entry for entry in SIDEBAR_ROUTES if entry.route in self._pages]
        for entry in shown:
            button = SidebarButton(entry.icon, entry.caption)
            button.setObjectName(f"route-{entry.route}")
            button.clicked.connect(lambda _checked=False, route=entry.route: self.switch_tab(route))
            self.sidebar[entry.route] = button
            if not entry.footer:
                layout.addWidget(button)
                layout.addSpacing(11)

        layout.addWidget(self._selector_view.widget)
        layout.addStretch(1)
        for entry in shown:
            if entry.footer:
                layout.addWidget(self.sidebar[entry.route])
                layout.addSpacing(8)

        self.btn_readings = IconButton(ADD_ICON, READINGS_CAPTION, "#FFFFFF")
        self.btn_readings.setObjectName("open-period-form")
        self.btn_readings.setProperty("role", "primary")
        self.btn_readings.clicked.connect(lambda _checked=False: self.show_readings_entry_dialog())
        footer = QHBoxLayout()
        footer.setContentsMargins(8, 0, 8, 16)
        footer.addWidget(self.btn_readings)
        layout.addLayout(footer)
        return sidebar

    def _build_log_banner(self) -> QWidget:
        self.log_banner_label = ElidedLabel()
        self.log_banner = _banner(
            "log-banner", (GlyphLabel(WARNING_ICON, "warning_ink", 16),), self.log_banner_label, "log", (
                ("open-log", OPEN_LOG_CAPTION, self.open_log),
                ("hide-log-banner", HIDE_BANNER_CAPTION, self.hide_log_banner),
            ),
        )
        return self.log_banner

    def _build_update_strip(self) -> QWidget:
        self.update_strip_label = TextLabel()
        self.update_strip = _banner(
            "update-strip", (), self.update_strip_label, "update", (
                *(
                    (f"{command.name.lower().replace('_', '-')}-update", command.value,
                     partial(self.perform_update_command, command))
                    for command in UpdateCommand
                ),
                ("hide-update-strip", HIDE_BANNER_CAPTION, self.hide_update_strip),
            ),
        )
        for button in self.update_strip.findChildren(QPushButton):
            # A click leaves the focus where the user works; Tab still reaches the commands.
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._update_buttons = {
            command: button for command in UpdateCommand
            for button in self.update_strip.findChildren(QPushButton) if button.text() == command.value
        }
        return self.update_strip

    # Shared window state

    def show_page(self, route: str) -> None:
        self._stack.setCurrentWidget(self._pages[route])

    def apply_sidebar_state(self) -> None:
        for route, button in self.sidebar.items():
            button.setEnabled(self.route_enabled(route))
            button.set_active(route == self.active_sidebar_route)
        self.btn_readings.setEnabled(self.readings_enabled)

    def refresh_page(self, route: str, *, restart: bool = False) -> None:
        try:
            super().refresh_page(route, restart=restart)
        except (DesktopWorkflowError, ValueError) as error:
            self.show_error_dialog("Помилка", command_error_message(error))

    def refresh_history_page(self, *, restart: bool) -> None:
        self.history.refresh(restart=restart)

    def refresh_dashboard(self) -> None:
        try:
            super().refresh_dashboard()
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", command_error_message(error))

    def show_dashboard_prompt(self, message: str | None) -> None:
        self._dashboard_prompt_label.setText(message or "")
        self._dashboard_prompt.setVisible(message is not None)
        self.dashboard.widget.setVisible(message is None)

    def show_dashboard(self, screen: DashboardScreen) -> None:
        self.dashboard.refresh(screen)

    def show_dashboard_guide(self, screen: DashboardScreen | None) -> QtPage:
        return self.dashboard.show_guide(screen)

    def show_details(self, screen: DetailsScreen, *, parent_title: str) -> None:
        self.details.show(screen, parent_title=parent_title)

    def show_log_banner(self, message: str | None) -> None:
        self.log_banner.setVisible(message is not None)
        if message is not None:
            self.log_banner_label.set_message(message)

    def show_update_strip(self, message: str | None, commands: Iterable[UpdateCommand]) -> None:
        shown = frozenset(commands)
        for command, button in self._update_buttons.items():
            if command not in shown:
                drop_focus(button)
            button.setVisible(command in shown)
        if message is not None:
            self.update_strip_label.setText(message)
        self.update_strip.setVisible(message is not None)

    def block_input(self, blocked: bool) -> None:
        content = self.centralWidget()
        if blocked is not content.isEnabled():
            return
        if blocked:
            self._focus_before_block = self.focusWidget()
            drop_focus(content)
            content.setEnabled(False)
            return
        content.setEnabled(True)
        focused, self._focus_before_block = self._focus_before_block, None
        if focused is not None and isValid(focused):
            focused.setFocus()

    # Effects

    def copy_text(self, text: str) -> None:
        self.effects.copy(text)

    def open_file(self, path: str) -> None:
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            raise OSError(f"No application opens {path}")

    def show_acknowledgement(
        self, title: str, message: str, role: str, parent: QWidget | None = None,
    ) -> None:
        show_acknowledgement(title, message, role, parent or self)
