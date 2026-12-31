"""Entry forms, the quick report and the export of both desktops."""
from collections.abc import Callable, Iterable
from typing import Any, Protocol

from application.desktop.contract import (
    BilledForm,
    ConflictError,
    DecimalField,
    DesktopWorkflowError,
    ExportArtifact,
    ExportForm,
    PaymentChoiceOption,
    PaymentForm,
    PeriodForm,
    PeriodFormMode,
    QuickReportScreen,
    RefreshTarget,
    SubmitBilled,
    SubmitExport,
    SubmitPayment,
    SubmitPeriod,
    ValidationError,
)
from application.desktop.interfaces import DesktopWorkflows
from core.households import HouseholdContext
from core.payments import PaymentAmountChoice
from presentation.command_errors import command_error_message

CANCEL_CAPTION = "Скасувати"
SAVE_CAPTION = "Зберегти"
PERIOD_TITLE = "Показники за період"
PERIOD_CAPTION = "Період (РРРР-ММ):"
NEW_READINGS_CAPTION = "Нові показники"
SAVED_READINGS_CAPTION = "Збережені показники"
BILLED_TITLE = "Сума постачальника"
PAYMENT_TITLE = "Виберіть суму для оплати"
CONFIRM_PAYMENT_CAPTION = "Підтвердити оплату"
EXPORT_TITLE = "Експорт"
EXPORT_START_CAPTION = "Початковий місяць:"
EXPORT_END_CAPTION = "Кінцевий місяць:"
REPORT_COPY_FEEDBACK_MS = 1500

SwitchAction = tuple[str, Callable[[], None]]


def field_caption(field: DecimalField) -> str:
    return f"{field.label} ({field.unit})" if field.unit else field.label


def validate_period_form(form: PeriodForm) -> None:
    keys = [field.key for group in form.groups for field in group.fields]
    if len(keys) != len(set(keys)):
        raise ValueError("Period form contains duplicate field keys")
    if any(
        group.can_edit != any(field.editable for field in group.fields)
        and not (_belongs_to_household(form) and not group.fields)
        for group in form.groups
    ):
        raise ValueError("Period form contains inconsistent group editability")


def period_can_be_saved(form: PeriodForm) -> bool:
    return (
        not _belongs_to_household(form)
        or form.can_save_without_values
        or any(group.can_edit for group in form.groups)
    )


def _belongs_to_household(form: PeriodForm) -> bool:
    return form.context is not None and form.context.household_id is not None


def shown_lock_hints(form: PeriodForm) -> frozenset[str]:
    """Keys of the fields that state their lock reason: one for each reason in a group."""
    shown = set()
    for group in form.groups:
        stated = {group.reading_status}
        for field in group.fields:
            if field.lock_reason and field.lock_reason not in stated:
                stated.add(field.lock_reason)
                shown.add(field.key)
    return frozenset(shown)


def validate_payment_form(form: PaymentForm) -> None:
    choices = [option.choice for option in form.options]
    if len(choices) != len(set(choices)):
        raise ValueError("Payment form contains duplicate choices")
    if any(option.enables_custom_amount != (option.choice is PaymentAmountChoice.CUSTOM) for option in form.options):
        raise ValueError("Only the custom payment choice may enable custom amount")
    if any(
        option.available and option.choice is not PaymentAmountChoice.CUSTOM and option.amount is None
        for option in form.options
    ):
        raise ValueError("Available fixed payment choices must have an amount")
    selected = [option for option in form.options if option.selected]
    if len(selected) != 1 or not selected[0].available:
        raise ValueError("Payment form must have one available selected choice")


def custom_amount_enabled(form: PaymentForm, selected: PaymentChoiceOption) -> bool:
    return selected.enables_custom_amount and form.custom_amount.editable


def validate_export_form(form: ExportForm) -> None:
    periods = form.periods
    if not periods:
        raise ValueError("Export form has no periods")
    if len(periods) != len(set(periods)):
        raise ValueError("Export form has duplicate periods")
    if form.default_start not in periods or form.default_end not in periods:
        raise ValueError("Export form defaults are not available")
    if form.default_start > form.default_end:
        raise ValueError("Export form default range is reversed")


class PeriodFormView(Protocol):
    def mark_stale(self) -> None: ...

    def focus_field(self, key: str) -> bool: ...


class BilledFormView(Protocol):
    def focus_amount(self) -> bool: ...


class PaymentFormView(Protocol):
    def focus_custom_amount(self) -> bool: ...


class FormWindow(Protocol):
    """A modal window of one desktop that holds form views."""

    def add_view(self, view: Any, *, visible: bool = True) -> None: ...

    def show_view(self, view: Any) -> None:
        """Show one of the added views in place of the others."""
        ...

    def present(self) -> None: ...

    def close_form(self) -> None: ...


class EntryFormFlows:
    """Open entry forms and submit what they return. A desktop supplies the hooks below."""

    def __init__(
        self,
        *,
        workflows: Callable[[], DesktopWorkflows],
        refresh: Callable[[Iterable[RefreshTarget]], None],
        validate_context: Callable[[HouseholdContext | None], bool],
        show_error: Callable[..., None],
    ):
        self._workflows = workflows
        self._refresh = refresh
        self._validate_context = validate_context
        self._show_error = show_error

    def open_readings(self, period: str | None = None) -> None:
        """Open saved readings for correction, or new ones while the month still accepts them."""
        workflows = self._workflows()
        try:
            form = workflows.period_form(period, installation_labels=True, amend=True)
        except DesktopWorkflowError as error:
            self._fail(error)
            return
        create_form = None
        if form.mode is PeriodFormMode.AMEND:
            try:
                candidate = workflows.period_form(form.period, installation_labels=True)
            except ValidationError:
                candidate = None
            if candidate is not None and candidate.mode is PeriodFormMode.CREATE:
                create_form = candidate

        window = self.form_window("Редагування показників" if period else "Зареєструвати показники")
        if create_form is None:
            window.add_view(self._period_view(window, form))
        else:
            saved = self._period_view(
                window, form, (NEW_READINGS_CAPTION, lambda: window.show_view(new)),
            )
            new = self._period_view(
                window, create_form, (SAVED_READINGS_CAPTION, lambda: window.show_view(saved)),
            )
            # Modal opening geometry uses the first form view.
            window.add_view(new)
            window.add_view(saved, visible=False)
        window.present()

    def _period_view(
        self, window: FormWindow, form: PeriodForm, switch_action: SwitchAction | None = None,
    ) -> PeriodFormView:
        def submit(command: SubmitPeriod) -> None:
            try:
                result = self._workflows().submit_period(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ConflictError):
                    view.mark_stale()
                if isinstance(error, ValidationError):
                    for problem in error.fields:
                        if view.focus_field(problem.field):
                            break
                self._fail(error)
                return
            targets = result.refresh
            if _belongs_to_household(form):
                targets |= {RefreshTarget.ACCOUNTS, RefreshTarget.METERS}
            self._refresh(targets)
            window.close_form()

        view = self.period_view(form, submit, window.close_form, switch_action)
        return view

    def open_billed(self, period: str, service_key: str) -> None:
        try:
            form = self._workflows().billed_form(period, service_key)
        except DesktopWorkflowError as error:
            self._fail(error)
            return
        window = self.form_window(f"Нарахування — {form.utility_title}")

        def submit(command: SubmitBilled) -> None:
            try:
                result = self._workflows().submit_billed(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError):
                    view.focus_amount()
                self._fail(error)
                return
            self._refresh(result.refresh)
            window.close_form()

        view = self.billed_view(form, submit, window.close_form)
        window.add_view(view)
        window.present()

    def open_payment(self, period: str, service_key: str) -> None:
        try:
            form = self._workflows().payment_form(period, service_key)
        except DesktopWorkflowError as error:
            self._fail(error)
            return
        window = self.form_window(f"Сплатити — {form.utility_title}")

        def submit(command: SubmitPayment) -> None:
            try:
                result = self._workflows().submit_payment(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError) and any(
                    problem.field == form.custom_amount.key for problem in error.fields
                ):
                    view.focus_custom_amount()
                self._fail(error)
                return
            self._refresh(result.refresh)
            window.close_form()

        view = self.payment_view(form, submit, window.close_form)
        window.add_view(view)
        window.present()

    def open_quick_report(self, period: str) -> None:
        try:
            screen = self._workflows().quick_report(period)
        except DesktopWorkflowError as error:
            self._fail(error)
            return

        def copy(text: str) -> bool:
            if not self._validate_context(screen.context):
                return False
            self.copy_text(text)
            return True

        window = self.form_window(screen.window_title)
        window.add_view(self.quick_report_view(screen, copy))
        window.present()

    def open_export(self) -> None:
        try:
            form = self._workflows().export_form()
        except DesktopWorkflowError as error:
            self._fail(error)
            return
        window = self.form_window(form.title)

        def submit(command: SubmitExport) -> None:
            try:
                artifact = self._workflows().build_export(command)
            except DesktopWorkflowError as error:
                self._show_error("Помилка", command_error_message(error), transient_for=window)
                return
            window.close_form()
            self.save_export(artifact)

        window.add_view(self.export_view(form, submit, window.close_form))
        window.present()

    def _fail(self, error: DesktopWorkflowError) -> None:
        self._show_error("Помилка", command_error_message(error))

    # Hooks of one desktop

    def form_window(self, title: str) -> FormWindow:
        raise NotImplementedError

    def period_view(
        self, form: PeriodForm, submit: Callable[[SubmitPeriod], None], cancel: Callable[[], None],
        switch_action: SwitchAction | None,
    ) -> PeriodFormView:
        raise NotImplementedError

    def billed_view(
        self, form: BilledForm, submit: Callable[[SubmitBilled], None], cancel: Callable[[], None],
    ) -> BilledFormView:
        raise NotImplementedError

    def payment_view(
        self, form: PaymentForm, submit: Callable[[SubmitPayment], None], cancel: Callable[[], None],
    ) -> PaymentFormView:
        raise NotImplementedError

    def quick_report_view(self, screen: QuickReportScreen, copy: Callable[[str], bool]) -> Any:
        raise NotImplementedError

    def export_view(
        self, form: ExportForm, submit: Callable[[SubmitExport], None], cancel: Callable[[], None],
    ) -> Any:
        raise NotImplementedError

    def copy_text(self, text: str) -> None:
        raise NotImplementedError

    def save_export(self, artifact: ExportArtifact) -> None:
        raise NotImplementedError
