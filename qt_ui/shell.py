from decimal import Decimal
from typing import Protocol

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import ActionKey, DesktopWorkflowError
from application.desktop_interfaces import DesktopReadWorkflows
from qt_ui.dashboard import QtDashboard
from qt_ui.details import QtDetails
from qt_ui.styles import QT_STYLE


class ShellDialogs(Protocol):
    def show_info(self, parent: QWidget, title: str, message: str) -> None: ...

    def show_error(self, parent: QWidget, title: str, message: str) -> None: ...


class QtMessageDialogs:
    def show_info(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        QMessageBox.information(parent, title, message)

    def show_error(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        QMessageBox.critical(parent, title, message)


class QtShell(QMainWindow):
    """Qt shell orchestrating read-only tracer screens."""

    def __init__(
        self,
        workflows: DesktopReadWorkflows,
        dialogs: ShellDialogs | None = None,
    ):
        super().__init__()
        self._workflows = workflows
        self._dialogs = dialogs or QtMessageDialogs()
        self._route = "dashboard"
        self.setWindowTitle("UtilityTracker")
        self.setMinimumSize(900, 640)
        self.resize(1200, 800)
        self.setStyleSheet(QT_STYLE)

        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self._build_sidebar())

        self._stack = QStackedWidget()
        self.dashboard = QtDashboard(workflows, self)
        self.details = QtDetails(self)
        self._dashboard_index = self._stack.addWidget(self.dashboard.widget)
        self._details_index = self._stack.addWidget(self.details.widget)
        root_layout.addWidget(self._stack, 1)
        self.setCentralWidget(root)
        self.refresh_dashboard()

    @property
    def current_route(self) -> str:
        return self._route

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(200)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 20, 16, 20)
        title = QLabel("UtilityTracker")
        title.setProperty("role", "sidebar-title")
        layout.addWidget(title)

        dashboard = QPushButton("Панель")
        dashboard.setObjectName("route-dashboard")
        dashboard.clicked.connect(
            lambda _checked=False: self.show_dashboard()
        )
        layout.addWidget(dashboard)
        for label in ("Історія", "Тарифи", "Рахунки"):
            placeholder = QPushButton(label)
            placeholder.setEnabled(False)
            placeholder.setToolTip("Ще не реалізовано в Qt preview")
            layout.addWidget(placeholder)
        layout.addStretch(1)
        preview = QLabel("Qt preview")
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        layout.addWidget(preview)
        return sidebar

    def refresh_dashboard(self) -> None:
        try:
            self.dashboard.refresh()
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))

    def show_dashboard(self) -> None:
        self._route = "dashboard"
        self._stack.setCurrentIndex(self._dashboard_index)
        self.refresh_dashboard()

    def open_dashboard_details(self, period: str) -> None:
        try:
            screen = self._workflows.details(period)
            self.details.show(screen)
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._route = "details"
        self._stack.setCurrentIndex(self._details_index)

    def close_details(self) -> None:
        self.show_dashboard()

    def open_quick_report(self, period: str) -> None:
        self._dialogs.show_info(
            self,
            "Qt preview",
            f"Швидкий звіт за {period} буде додано в наступному Qt slice.",
        )

    def perform_dashboard_action(
        self,
        key: ActionKey,
        period: str,
        service_key: str,
    ) -> None:
        self._dialogs.show_info(
            self,
            "Qt preview",
            f"Дія «{key.value}» для {service_key} за {period} "
            "ще не доступна в Qt preview.",
        )

    def copy_amount(self, amount: Decimal) -> None:
        clipboard = QApplication.clipboard()
        clipboard.setText(f"{amount:.2f}")
