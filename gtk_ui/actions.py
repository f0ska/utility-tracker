"""GTK windows and views of the shared entry forms, and shell dialogs."""
from gtk_ui.billing_forms import GtkBilledForm, GtkPaymentForm
from gtk_ui.dialogs import ModalWindow
from gtk_ui.form_style import acknowledgement_body
from gtk_ui.households.page import HouseholdEditor
from gtk_ui.households.workspace import add_household_editor
from gtk_ui.period_form import GtkPeriodForm
from gtk_ui.reporting_forms import GtkExportForm, GtkQuickReport
from presentation.entry_forms import EntryFormFlows


class GtkEntryForms(EntryFormFlows):
    def __init__(self, *, parent, effects, **flows):
        super().__init__(**flows)
        self._parent = parent
        self._effects = effects

    def form_window(self, title):
        return ModalWindow(title=title, transient_for=self._parent(), modal=True)

    def period_view(self, form, submit, cancel, switch_action):
        if switch_action is None:
            return GtkPeriodForm(form, submit, cancel)
        return GtkPeriodForm(form, submit, cancel, switch_action=switch_action)

    def billed_view(self, form, submit, cancel):
        return GtkBilledForm(form, submit, cancel)

    def payment_view(self, form, submit, cancel):
        return GtkPaymentForm(form, submit, cancel)

    def quick_report_view(self, screen, copy):
        return GtkQuickReport(screen, copy)

    def export_view(self, form, submit, cancel):
        return GtkExportForm(form, submit, cancel)

    def copy_text(self, text):
        self._effects().copy(text)

    def save_export(self, artifact):
        self._effects().save_export(self._parent(), artifact)


def show_household_creation(parent, create, created, dialogs):
    editor = add_household_editor(HouseholdEditor("Нова оселя", created, parent), create)
    dialogs.append(editor)
    editor.window.present()


def show_acknowledgement(title, message, role, parent):
    dialog = ModalWindow(title=title, transient_for=parent, modal=True)
    dialog.get_content_area().append(acknowledgement_body(message, role, dialog.destroy))
    dialog.present()
