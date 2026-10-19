# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    BalanceAdjustmentForm,
    BalanceAdjustmentKind,
    PaymentCancellationForm,
    SubmitBalanceAdjustment,
    SubmitBalanceAdjustmentCancellation,
    SubmitPaymentCancellation,
)


def _modal_box():
    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=12,
    )
    box.set_margin_start(20)
    box.set_margin_end(20)
    box.set_margin_top(20)
    box.set_margin_bottom(20)
    return box


class GtkPaymentCancellationForm:
    """GTK adapter for selecting and reversing an immutable payment."""

    def __init__(
        self,
        form: PaymentCancellationForm,
        on_submit: Callable[[SubmitPaymentCancellation], None],
        on_cancel: Callable[[], None],
    ):
        ids = [payment.id for payment in form.payments]
        if not ids:
            raise ValueError("Payment cancellation form is empty")
        if len(ids) != len(set(ids)):
            raise ValueError("Payment cancellation form has duplicate IDs")

        self._form = form
        self._on_submit = on_submit
        self._payment_buttons = {}
        self._root = _modal_box()

        first = None
        for payment in form.payments:
            label = f"{payment.amount:.2f} грн"
            if payment.paid_date:
                label += f" — {payment.paid_date}"
            button = Gtk.CheckButton(label=label)
            if first is None:
                first = button
                button.set_active(True)
            else:
                button.set_group(first)
            self._payment_buttons[payment.id] = button
            self._root.append(button)

        self._reason = Gtk.Entry()
        self._reason.set_placeholder_text("Причина скасування")
        self._root.append(self._reason)

        buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
        )
        buttons.set_halign(Gtk.Align.START)
        buttons.set_margin_top(16)
        confirm = Gtk.Button(label="Скасувати оплату")
        confirm.add_css_class("btn-warning")
        confirm.connect("clicked", self._submit)
        close = Gtk.Button(label="Назад")
        close.add_css_class("btn-secondary")
        close.connect("clicked", lambda _button: on_cancel())
        buttons.append(confirm)
        buttons.append(close)
        self._root.append(buttons)

    @property
    def widget(self):
        return self._root

    def focus_reason(self) -> bool:
        return bool(self._reason.grab_focus())

    def _submit(self, _button):
        payment_id = next(
            key for key, button in self._payment_buttons.items()
            if button.get_active()
        )
        self._on_submit(self._form.submission(
            payment_id,
            self._reason.get_text(),
        ))


class GtkBalanceAdjustmentForm:
    """GTK adapter for opening credit/debt and selecting reversals."""

    def __init__(
        self,
        form: BalanceAdjustmentForm,
        on_submit: Callable[[SubmitBalanceAdjustment], None],
        on_cancel: Callable[[], None],
        on_reverse: Callable[[int | str], None],
    ):
        ids = [adjustment.id for adjustment in form.adjustments]
        if len(ids) != len(set(ids)):
            raise ValueError("Balance adjustment form has duplicate IDs")
        if not form.account_key.strip():
            raise ValueError("Balance adjustment form has an empty account key")

        self._form = form
        self._on_submit = on_submit
        self._root = _modal_box()
        balance = Gtk.Label(
            label=f"Поточний баланс: {form.current_balance:.2f} грн"
        )
        balance.set_halign(Gtk.Align.START)
        self._root.append(balance)

        self._period = Gtk.Entry()
        self._period.set_text(form.effective_period)
        self._period.set_placeholder_text("Період РРРР-ММ")
        self._root.append(self._period)

        self._credit = Gtk.CheckButton(label="Переплата")
        self._debt = Gtk.CheckButton(label="Борг")
        self._debt.set_group(self._credit)
        self._credit.set_active(True)
        self._root.append(self._credit)
        self._root.append(self._debt)

        self._amount = Gtk.Entry()
        self._amount.set_placeholder_text("Сума, грн")
        self._root.append(self._amount)
        self._reason = Gtk.Entry()
        self._reason.set_placeholder_text("Причина коригування")
        self._root.append(self._reason)

        if form.adjustments:
            title = Gtk.Label(label="Активні коригування:")
            title.set_halign(Gtk.Align.START)
            title.add_css_class("card-title")
            self._root.append(title)
        for adjustment in form.adjustments:
            row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=6,
            )
            label = Gtk.Label(label=(
                f"{adjustment.period}: {adjustment.amount:+.2f} грн — "
                f"{adjustment.reason}"
            ))
            label.set_hexpand(True)
            label.set_halign(Gtk.Align.START)
            row.append(label)
            reverse = Gtk.Button(label="Скасувати")
            reverse.add_css_class("btn-warning")
            reverse.connect(
                "clicked",
                lambda _button, adjustment_id=adjustment.id:
                    on_reverse(adjustment_id),
            )
            row.append(reverse)
            self._root.append(row)

        buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
        )
        buttons.set_halign(Gtk.Align.START)
        buttons.set_margin_top(16)
        save = Gtk.Button(label="Зберегти коригування")
        save.add_css_class("btn-primary")
        save.connect("clicked", self._submit)
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class("btn-secondary")
        cancel.connect("clicked", lambda _button: on_cancel())
        buttons.append(save)
        buttons.append(cancel)
        self._root.append(buttons)

    @property
    def widget(self):
        return self._root

    def focus_field(self, key: str) -> bool:
        fields = {
            "balance_adjustment.period": self._period,
            "balance_adjustment.amount": self._amount,
            "balance_adjustment.reason": self._reason,
        }
        field = fields.get(key)
        return bool(field and field.grab_focus())

    def _submit(self, _button):
        kind = (
            BalanceAdjustmentKind.CREDIT.value
            if self._credit.get_active()
            else BalanceAdjustmentKind.DEBT.value
        )
        self._on_submit(self._form.submission(
            kind,
            self._amount.get_text(),
            self._reason.get_text(),
            self._period.get_text(),
        ))


class GtkBalanceAdjustmentCancellationForm:
    """GTK adapter for reversing one existing balance adjustment."""

    def __init__(
        self,
        form: BalanceAdjustmentForm,
        adjustment_id: int | str,
        on_submit: Callable[
            [SubmitBalanceAdjustmentCancellation],
            None,
        ],
    ):
        if adjustment_id not in {
            adjustment.id for adjustment in form.adjustments
        }:
            raise ValueError("Balance adjustment is not in the form")

        self._form = form
        self._adjustment_id = adjustment_id
        self._on_submit = on_submit
        self._root = _modal_box()
        self._reason = Gtk.Entry()
        self._reason.set_placeholder_text("Причина скасування")
        self._root.append(self._reason)
        confirm = Gtk.Button(label="Скасувати коригування")
        confirm.add_css_class("btn-warning")
        confirm.set_halign(Gtk.Align.START)
        confirm.set_margin_top(16)
        confirm.connect("clicked", self._submit)
        self._root.append(confirm)

    @property
    def widget(self):
        return self._root

    def focus_reason(self) -> bool:
        return bool(self._reason.grab_focus())

    def _submit(self, _button):
        self._on_submit(self._form.cancellation(
            self._adjustment_id,
            self._reason.get_text(),
        ))
