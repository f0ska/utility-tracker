"""Qt windows and views of the shared entry forms."""
from typing import Any, Protocol

from PySide6.QtWidgets import QWidget

from application.desktop.contract import ExportArtifact
from presentation.entry_forms import EntryFormFlows
from qt_ui.billing_forms import QtBilledForm, QtPaymentForm
from qt_ui.dialogs import ModalWindow
from qt_ui.period_form import QtPeriodForm
from qt_ui.reporting_forms import QtExportForm, QtQuickReport


class ShellEffects(Protocol):
    def copy(self, text: str) -> None: ...

    def save_export(self, parent: QWidget, artifact: ExportArtifact) -> None: ...


class QtEntryForms(EntryFormFlows):
    def __init__(self, parent: QWidget, effects: ShellEffects, **flows: Any):
        super().__init__(**flows)
        self._parent = parent
        self._effects = effects

    def form_window(self, title: str) -> ModalWindow:
        return ModalWindow(title, self._parent)

    def period_view(self, form, submit, cancel, switch_action) -> QtPeriodForm:
        return QtPeriodForm(form, submit, cancel, switch_action=switch_action)

    def billed_view(self, form, submit, cancel) -> QtBilledForm:
        return QtBilledForm(form, submit, cancel)

    def payment_view(self, form, submit, cancel) -> QtPaymentForm:
        return QtPaymentForm(form, submit, cancel)

    def quick_report_view(self, screen, copy) -> QtQuickReport:
        return QtQuickReport(screen, copy)

    def export_view(self, form, submit, cancel) -> QtExportForm:
        return QtExportForm(form, submit, cancel)

    def copy_text(self, text: str) -> None:
        self._effects.copy(text)

    def save_export(self, artifact: ExportArtifact) -> None:
        self._effects.save_export(self._parent, artifact)
