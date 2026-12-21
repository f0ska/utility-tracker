"""Run GTK shell dialogs and submit their retained commands."""
from application import DesktopWorkflowError, RefreshTarget, ValidationError
from application.desktop.contract import ConflictError, PeriodFormMode
from gtk_ui.billing_forms import GtkBilledForm, GtkPaymentForm
from gtk_ui.dialogs import ModalWindow
from gtk_ui.form_style import acknowledgement_body
from gtk_ui.households.page import HouseholdEditor
from gtk_ui.households.workspace import add_household_editor
from gtk_ui.ledger_forms import GtkPaymentCancellationForm
from gtk_ui.period_form import GtkPeriodForm
from gtk_ui.reporting_forms import GtkExportForm, GtkQuickReport


class GtkShellActions:
    def __init__(
        self, *, parent, workflows, effects, refresh,
        validate_context, show_success, show_error,
    ):
        self._parent = parent
        self._workflows = workflows
        self._effects = effects
        self._apply_refreshes = refresh
        self._validate_retained_context = validate_context
        self.show_success_dialog = show_success
        self.show_error_dialog = show_error

    @property
    def workflows(self):
        return self._workflows()

    def show_readings_entry_dialog(self, period=None, *, require_editable=False):
        title = "Редагування показників" if period else "Зареєструвати показники"
        try:
            form = self.workflows.period_form(period, installation_labels=True, amend=not require_editable)
        except DesktopWorkflowError as error:
            if require_editable:
                raise
            self.show_error_dialog("Помилка", str(error))
            return
        if require_editable and form.mode is not PeriodFormMode.CREATE:
            raise ValueError("Цей період уже збережено. Оновіть дані та спробуйте знову.")

        create_form = None
        if not require_editable and form.mode is PeriodFormMode.AMEND:
            try:
                candidate = self.workflows.period_form(form.period, installation_labels=True)
            except ValidationError:
                candidate = None
            if candidate is not None and candidate.mode is PeriodFormMode.CREATE:
                create_form = candidate

        dialog = ModalWindow(title=title, transient_for=self._parent(), modal=True)
        content = dialog.get_content_area()
        period_form = None
        active_form = form

        def submit(command):
            try:
                result = self.workflows.submit_period(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ConflictError):
                    period_form.mark_stale()
                if isinstance(error, ValidationError):
                    for problem in error.fields:
                        if period_form.focus_field(problem.field):
                            break
                self.show_error_dialog("Помилка", str(error))
                return
            targets = result.refresh
            if active_form.context is not None and active_form.context.household_id is not None:
                targets |= {RefreshTarget.ACCOUNTS, RefreshTarget.METERS}
            elif require_editable:
                targets |= {RefreshTarget.METERS}
            self._apply_refreshes(targets)
            dialog.destroy()

        def switch_to(target, widget):
            nonlocal active_form, period_form
            period_form.widget.set_visible(False)
            active_form, period_form = target, widget
            period_form.widget.set_visible(True)

        if create_form is None:
            period_form = GtkPeriodForm(form, submit, dialog.destroy)
            content.append(period_form.widget)
        else:
            saved = GtkPeriodForm(
                form, submit, dialog.destroy,
                switch_action=("Нові показники", lambda: switch_to(create_form, ordinary)),
            )
            ordinary = GtkPeriodForm(
                create_form, submit, dialog.destroy,
                switch_action=("Збережені показники", lambda: switch_to(form, saved)),
            )
            saved.widget.set_visible(False)
            content.append(saved.widget)
            content.append(ordinary.widget)
            active_form, period_form = create_form, ordinary
        dialog.present()

    def on_enter_billed_clicked(self, period, service):
        try:
            form = self.workflows.billed_form(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        dialog = ModalWindow(
            title=f"Нарахування — {form.utility_title}",
            transient_for=self._parent(),
            modal=True,
        )

        billed_form = None

        def submit(command):
            try:
                result = self.workflows.submit_billed(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError):
                    billed_form.focus_amount()
                self.show_error_dialog("Помилка", str(error))
                return
            self._apply_refreshes(result.refresh)
            dialog.destroy()

        billed_form = GtkBilledForm(
            form,
            submit,
            dialog.destroy,
        )
        dialog.get_content_area().append(billed_form.widget)
        dialog.present()

    def on_pay_clicked(self, period, service):
        try:
            form = self.workflows.payment_form(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return

        dialog = ModalWindow(
            title=f"Сплатити — {form.utility_title}",
            transient_for=self._parent(),
            modal=True,
        )

        payment_form = None

        def submit(command):
            try:
                result = self.workflows.submit_payment(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError) and any(
                    problem.field == form.custom_amount.key
                    for problem in error.fields
                ):
                    payment_form.focus_custom_amount()
                self.show_error_dialog("Помилка", str(error))
                return
            self._apply_refreshes(result.refresh)
            dialog.destroy()

        payment_form = GtkPaymentForm(
            form,
            submit,
            dialog.destroy,
        )
        dialog.get_content_area().append(payment_form.widget)
        dialog.present()

    def on_skip_clicked(self, period, service):
        try:
            result = self.workflows.skip_payment(period, service, self.workflows.context)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_success_dialog("Успішно", result.notice)
        self._apply_refreshes(result.refresh)

    def on_cancel_skip_clicked(self, period, service):
        try:
            result = self.workflows.cancel_skip(period, service, self.workflows.context)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_success_dialog("Успішно", result.notice)
        self._apply_refreshes(result.refresh)

    def on_cancel_payment_clicked(self, period, service):
        try:
            form = self.workflows.payment_cancellation_form(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return

        dialog = ModalWindow(
            title=f"Скасувати оплату — {form.utility_title}",
            transient_for=self._parent(),
            modal=True,
        )

        cancellation_form = None

        def submit(command):
            try:
                result = self.workflows.cancel_payment(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError):
                    cancellation_form.focus_reason()
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_success_dialog("Успішно", result.notice)
            self._apply_refreshes(result.refresh)
            dialog.destroy()

        cancellation_form = GtkPaymentCancellationForm(
            form,
            submit,
            dialog.destroy,
        )
        dialog.get_content_area().append(cancellation_form.widget)
        dialog.present()

    def show_report_modal(self, period):
        try:
            screen = self.workflows.quick_report(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return

        dialog = ModalWindow(
            title=screen.window_title, transient_for=self._parent(), modal=True,
        )

        context = screen.context
        def copy(text):
            if not self._validate_retained_context(context):
                return False
            self._effects().copy(text)
            return True
        report = GtkQuickReport(screen, copy)
        dialog.get_content_area().append(report.widget)

        dialog.present()

    def export(self):
        try:
            form = self.workflows.export_form()
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return

        dialog = ModalWindow(
            title=form.title, transient_for=self._parent(), modal=True,
        )

        def submit(command):
            try:
                artifact = self.workflows.build_export(command)
            except DesktopWorkflowError as error:
                self.show_error_dialog(
                    "Помилка",
                    str(error),
                    transient_for=dialog,
                )
                return
            dialog.destroy()
            self._effects().save_export(self._parent(), artifact)

        export_form = GtkExportForm(form, submit, dialog.destroy)
        dialog.get_content_area().append(export_form.widget)

        dialog.present()


def show_household_creation(parent, create, created, dialogs):
    editor = add_household_editor(HouseholdEditor("Нова оселя", created, parent), create)
    dialogs.append(editor)
    editor.window.present()


def show_acknowledgement(title, message, role, parent):
    dialog = ModalWindow(title=title, transient_for=parent, modal=True)
    dialog.get_content_area().append(acknowledgement_body(message, role, dialog.destroy))
    dialog.present()
