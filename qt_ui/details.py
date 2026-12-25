from collections.abc import Iterable, Sequence
from typing import Protocol

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from application.desktop.contract import (
    DataTable,
    DetailsScreen,
    RowRole,
    UtilityDetailsTab,
)
from presentation.details import (
    SETTLEMENTS_TITLE,
    SUMMARY_TAB,
    SUMMARY_TITLE,
    is_numeric,
)
from qt_ui.controls import TextLabel
from qt_ui.form_style import PageTitle, action_button, heading_row, page_layout
from qt_ui.layouts import TableLayout
from qt_ui.scrolling import ScrollArea


class _Tabs(QTabWidget):
    """Tabs as tall as their tallest page."""

    def heightForWidth(self, width: int) -> int:
        pages = [page for index in range(self.count()) if (page := self.widget(index)) is not None]
        return self.tabBar().sizeHint().height() + max((page.heightForWidth(width) for page in pages), default=0)


class DetailsCallbacks(Protocol):
    def close_details(self) -> None: ...


class QtDetails:
    """Qt adapter for normalized period details."""

    def __init__(self, callbacks: DetailsCallbacks):
        self._callbacks = callbacks
        self._root = ScrollArea()

    @property
    def widget(self) -> ScrollArea:
        return self._root

    def show(self, screen: DetailsScreen, *, parent_title: str | None = None) -> None:
        self._root.replace_content(self._build_content(screen, parent_title))

    def _build_content(self, screen: DetailsScreen, parent_title: str | None) -> QWidget:
        content = QWidget()
        content.setObjectName("details")
        layout = page_layout(content)

        back = action_button(screen.back_label, self._callbacks.close_details)
        back.setObjectName("details-back")
        layout.addLayout(heading_row(PageTitle(screen.title, parent_title), [back]))

        surface = QFrame()
        surface.setProperty("role", "tabs")
        surface_layout = QVBoxLayout(surface)
        surface_layout.setContentsMargins(0, 0, 0, 0)
        tabs = _Tabs()
        tabs.addTab(self._summary_tab(screen), SUMMARY_TAB)
        for utility in screen.utilities:
            tabs.addTab(self._utility_tab(utility), utility.title)
        surface_layout.addWidget(tabs)
        layout.addWidget(surface)
        layout.addStretch(1)
        return content

    @staticmethod
    def _tab(parts: Iterable[QWidget]) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)
        for part in parts:
            layout.addWidget(part)
        layout.addStretch(1)
        return tab

    def _summary_tab(self, screen: DetailsScreen) -> QWidget:
        return self._tab((
            TextLabel(SUMMARY_TITLE, role="section-title"),
            self._table(screen.summary),
            TextLabel(SETTLEMENTS_TITLE, role="section-title"),
            self._table(screen.settlements),
        ))

    def _utility_tab(self, utility: UtilityDetailsTab) -> QWidget:
        parts: list[QWidget] = [TextLabel(utility.title, role="section-title")]
        if utility.account_text:
            parts.append(TextLabel(utility.account_text, role="value-label"))
        if utility.readings:
            parts.append(self._table(utility.readings))
        if utility.calculation:
            parts.append(self._table(utility.calculation))
        elif utility.calculation_message:
            parts.append(TextLabel(utility.calculation_message, role="value-label"))
        if utility.totals:
            parts.append(self._cells(2, [
                cell
                for label, value in utility.totals
                for cell in (self._cell(label, total=True), self._cell(value, numeric=is_numeric(value)))
            ]))
        return self._tab(parts)

    def _table(self, model: DataTable) -> QWidget:
        return self._cells(len(model.headers), [
            *(self._cell(heading, header=True) for heading in model.headers),
            *(
                self._cell(value, total=row.role is RowRole.TOTAL, numeric=is_numeric(value))
                for row in model.rows for value in row.values
            ),
        ])

    @staticmethod
    def _cells(columns: int, cells: Sequence[QWidget]) -> QWidget:
        table = QWidget()
        layout = TableLayout(columns, table)
        for cell in cells:
            layout.addWidget(cell)
        return table

    @staticmethod
    def _cell(text: str, *, header: bool = False, total: bool = False, numeric: bool = False) -> TextLabel:
        cell = TextLabel(text, role="table-header" if header else "table-cell")
        cell.setProperty("total", total)
        cell.setAlignment(
            (Qt.AlignmentFlag.AlignRight if numeric else Qt.AlignmentFlag.AlignLeft)
            | Qt.AlignmentFlag.AlignVCenter
        )
        return cell
