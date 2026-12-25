"""Assemble the Qt main window and render the shared window state in it."""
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

import app_logging
from application.desktop.contract import (
    DashboardScreen,
    DesktopWorkflowError,
    DetailsScreen,
)
from application.desktop.interfaces import DesktopWorkflows
from presentation.navigation import (
    CATALOGUE,
    DASHBOARD,
    DETAILS,
    HIDE_LOG_BANNER_CAPTION,
    HISTORY,
    LOG_BANNER_REFRESH_SECONDS,
    METERS,
    OPEN_LOG_CAPTION,
    READINGS_CAPTION,
    SERVICE_ACCOUNT,
    SERVICES,
    SIDEBAR_ROUTES,
    GuideState,
    ShellNavigation,
    SidebarRoute,
)
from presentation.sidebar_icons import ADD_ICON, WARNING_ICON
from qt_ui.controls import ElidedLabel, GlyphLabel, IconButton, LogoLabel
from qt_ui.dashboard import QtDashboard
from qt_ui.details import QtDetails
from qt_ui.dialogs import show_acknowledgement
from qt_ui.effects import QtShellEffects
from qt_ui.entry_forms import QtEntryForms, ShellEffects
from qt_ui.form_style import PAGE_MARGIN
from qt_ui.history import QtHistory
from qt_ui.households.accounts import QtHouseholdAccounts
from qt_ui.households.meters import QtHouseholdMeters
from qt_ui.households.services import QtHouseholdServices
from qt_ui.households.tariffs import QtHouseholdTariffs
from qt_ui.households.workspace import QtHouseholdShell
from qt_ui.scrolling import PageStack
from qt_ui.sidebar_icons import SidebarButton

# Pages that shared screens replace; they have no route of their own there.
_TARIFFS = "tariffs"
_ACCOUNTS = "accounts"
_INTERIM_ROUTES = (
    SidebarRoute(_TARIFFS, "Тарифи", "tariffs"),
    SidebarRoute(_ACCOUNTS, "Рахунки", "accounts"),
)
_INTERIM_PAGES = {CATALOGUE: _TARIFFS, SERVICE_ACCOUNT: _ACCOUNTS}


class QtShell(ShellNavigation, QMainWindow):
    """Qt pages, forms and effects behind the shared navigation."""

    application_log = app_logging

    def __init__(self, workflows: DesktopWorkflows, effects: ShellEffects | None = None):
        super().__init__()
        self.workflows = workflows
        self.effects = effects or QtShellEffects(self.show_success_dialog, self.show_error_dialog)
        self._initialize_shell_navigation()
        self.entry_forms = QtEntryForms(self, self.effects, **self._entry_form_effects())
        self.setWindowTitle("UtilityTracker")
        self.setMinimumSize(1024, 700)
        self.resize(1200, 800)

        self._stack = PageStack()
        self._pages: dict[str, QWidget] = {}
        self._build_pages()

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        content.addWidget(self._build_log_banner())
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

    def _build_pages(self) -> None:
        self.dashboard = QtDashboard(self.workflows, self)
        self.history = QtHistory(self.workflows, self)
        self.details = QtDetails(self)
        self.meters = QtHouseholdMeters(self.workflows, self._household_changed)
        self.services = QtHouseholdServices(self.workflows, self._household_changed)
        self.tariffs = QtHouseholdTariffs(self.workflows, self._household_changed)
        self.accounts = QtHouseholdAccounts(self.workflows, self._household_changed)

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

        for route, page in (
            (DASHBOARD, dashboard_page),
            (HISTORY, self.history.widget),
            (DETAILS, self.details.widget),
            (METERS, self.meters.widget),
            (SERVICES, self.services.widget),
            (_TARIFFS, self.tariffs.widget),
            (_ACCOUNTS, self.accounts.widget),
        ):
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
        for entry in (*shown, *_INTERIM_ROUTES):
            button = SidebarButton(entry.icon, entry.caption)
            button.setObjectName(f"route-{entry.route}")
            button.clicked.connect(lambda _checked=False, route=entry.route: self.switch_tab(route))
            self.sidebar[entry.route] = button
            layout.addWidget(button)
            layout.addSpacing(11)

        self.household_shell = QtHouseholdShell(
            self.workflows, self._workspace_changed, open_create=self._open_household_creation,
        )
        layout.addWidget(self.household_shell.widget)
        layout.addStretch(1)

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
        self.log_banner = QWidget()
        outer = QVBoxLayout(self.log_banner)
        outer.setContentsMargins(16, 8, 16, 0)
        frame = QFrame()
        frame.setObjectName("log-banner")
        outer.addWidget(frame)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(10)
        layout.addWidget(GlyphLabel(WARNING_ICON, "warning_ink", 16))
        self.log_banner_label = ElidedLabel()
        layout.addWidget(self.log_banner_label, 1)
        for name, caption, command in (
            ("open-log", OPEN_LOG_CAPTION, self.open_log),
            ("hide-log-banner", HIDE_LOG_BANNER_CAPTION, self.hide_log_banner),
        ):
            button = QPushButton(caption)
            button.setObjectName(name)
            button.setProperty("role", "log")
            button.clicked.connect(lambda _checked=False, run=command: run())
            layout.addWidget(button)
        self.log_banner.hide()
        return self.log_banner

    # Shared window state

    def show_page(self, route: str) -> None:
        self._stack.setCurrentWidget(self._pages[route])

    def apply_sidebar_state(self) -> None:
        for route, button in self.sidebar.items():
            button.setEnabled(self.route_enabled(route))
            button.set_active(route == self.active_sidebar_route)
        self.btn_readings.setEnabled(self.readings_enabled)

    def show_household_selector(self, *, managing: bool, on_management_page: bool) -> None:
        del managing, on_management_page  # Qt has no management page yet.
        self.household_shell.refresh()

    def refresh_page(self, route: str, *, restart: bool = False) -> None:
        page = _INTERIM_PAGES.get(route, route)
        if page != SERVICES and not self._workspace_actions_allowed():
            return
        try:
            if page == HISTORY:
                self.history.refresh(restart=restart)
                return
            {
                METERS: self.meters,
                SERVICES: self.services,
                _TARIFFS: self.tariffs,
                _ACCOUNTS: self.accounts,
            }[page].refresh()
        except (DesktopWorkflowError, ValueError) as error:
            self.show_error_dialog("Помилка", str(error))

    def refresh_dashboard(self) -> None:
        try:
            super().refresh_dashboard()
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))

    def show_dashboard_prompt(self, message: str | None) -> None:
        self._dashboard_prompt_label.setText(message or "")
        self._dashboard_prompt.setVisible(message is not None)
        self.dashboard.widget.setVisible(message is None)

    def show_dashboard(self, screen: DashboardScreen) -> None:
        self.dashboard.refresh(screen)

    def show_dashboard_guide(self, guide: GuideState, screen: DashboardScreen | None) -> None:
        del guide  # The dashboard states what is missing until Qt has the guide.
        self.dashboard.refresh(screen)

    def show_details(self, screen: DetailsScreen, *, parent_title: str) -> None:
        self.details.show(screen, parent_title=parent_title)

    def _open_household_creation(self) -> None:
        self.household_shell.open_creation()

    def show_log_banner(self, message: str | None) -> None:
        self.log_banner.setVisible(message is not None)
        if message is not None:
            self.log_banner_label.set_message(message)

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
