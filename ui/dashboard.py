# pyright: reportMissingImports=false
from decimal import Decimal
from typing import Protocol

import gi

from core.households import HouseholdContext

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    ActionKey,
    DashboardScreen,
    ReminderTone,
)


class DashboardReader(Protocol):
    """Narrow type view of the existing DesktopWorkflow seam."""

    def dashboard(self) -> DashboardScreen: ...


class DashboardCallbacks(Protocol):
    def perform_dashboard_action(
        self,
        key: ActionKey,
        period: str,
        service_key: str,
    ) -> None: ...

    def open_retained_dashboard_details(self, period: str, context: HouseholdContext | None) -> None: ...

    def open_retained_quick_report(self, period: str, context: HouseholdContext | None) -> None: ...

    def copy_retained_amount(self, amount: Decimal, context: HouseholdContext | None) -> None: ...


class GtkDashboard:
    """GTK adapter for the complete dashboard screen."""

    def __init__(
        self,
        workflows: DashboardReader,
        callbacks: DashboardCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._selected_amounts: dict[str, Decimal] = {}
        self._selected_checks = {}
        self._selection_summary_label = ""

        self._root = Gtk.ScrolledWindow()
        self._root.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )
        self._box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
        )
        self._box.add_css_class("dashboard-container")
        self._root.set_child(self._box)

    @property
    def widget(self):
        return self._root

    def refresh(self):
        self._clear_container(self._box)
        self._selected_amounts = {}
        self._selected_checks = {}

        screen = self._workflows.dashboard()
        if screen.selection_policy != "one_per_service":
            raise ValueError(
                f"Unsupported dashboard selection policy: "
                f"{screen.selection_policy!r}"
            )
        self._selection_summary_label = screen.selection_summary_label

        self._append_reminders(screen)
        self._append_selection_total()
        self._append_header(screen)

        spacer = Gtk.Box()
        spacer.set_size_request(-1, 8)
        self._box.append(spacer)

        if screen.empty_message:
            no_data = Gtk.Label(label=screen.empty_message)
            no_data.set_margin_top(40)
            self._box.append(no_data)
            return

        grid = Gtk.Grid()
        grid.set_row_spacing(12)
        grid.set_column_spacing(12)
        grid.set_row_homogeneous(True)
        grid.set_column_homogeneous(True)
        self._box.append(grid)

        for index, card_model in enumerate(screen.cards):
            self._append_card(
                grid,
                index % 2,
                index // 2,
                screen.period,
                card_model,
                screen.context,
                span_full_row=(
                    len(screen.cards) % 2 == 1
                    and index == len(screen.cards) - 1
                ),
            )

    def _append_reminders(self, screen):
        for reminder in screen.reminders:
            banner_class = (
                "reminder-banner"
                if reminder.tone is ReminderTone.WARNING
                else "reminder-banner-info"
            )
            banner = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=5,
            )
            banner.add_css_class(banner_class)

            title = Gtk.Label(label=reminder.title)
            title.set_halign(Gtk.Align.START)
            title.add_css_class("banner-title")
            banner.append(title)

            message = Gtk.Label(label=reminder.message)
            message.set_halign(Gtk.Align.START)
            banner.append(message)
            self._box.append(banner)

    def _append_selection_total(self):
        self._total_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
        )
        self._total_box.add_css_class("selection-total")
        self._total_box.set_halign(Gtk.Align.FILL)
        self._total_label = Gtk.Label()
        self._total_label.set_halign(Gtk.Align.START)
        self._total_label.set_hexpand(True)
        self._total_box.append(self._total_label)
        self._total_box.set_visible(False)
        self._box.append(self._total_box)

    def _append_header(self, screen):
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        title_box.set_valign(Gtk.Align.CENTER)

        period_label = Gtk.Label(label=screen.title)
        period_label.set_halign(Gtk.Align.START)
        period_label.set_valign(Gtk.Align.CENTER)
        period_label.add_css_class("dashboard-section-title")
        period_label.set_hexpand(True)
        title_box.append(period_label)

        if screen.show_quick_report:
            report = Gtk.Button(label="Швидкий звіт")
            report.add_css_class("btn-secondary")
            report.set_valign(Gtk.Align.CENTER)
            report.connect(
                "clicked",
                lambda _button, period=screen.period, context=screen.context:
                    self._callbacks.open_retained_quick_report(period, context),
            )
            title_box.append(report)

        if screen.show_details:
            details = Gtk.Button(label="Детально")
            details.add_css_class("btn-secondary")
            details.set_valign(Gtk.Align.CENTER)
            details.set_margin_start(6)
            details.connect(
                "clicked",
                lambda _button, period=screen.period, context=screen.context:
                    self._callbacks.open_retained_dashboard_details(period, context),
            )
            title_box.append(details)

        self._box.append(title_box)

    def _perform_action(self, action, period, service):
        retained = getattr(self._callbacks, 'perform_retained_dashboard_action', None)
        if retained is not None and action.command is not None:
            retained(action.command)
        else:
            self._callbacks.perform_dashboard_action(action.key, period, service)

    def _append_card(
        self,
        grid,
        column,
        row,
        period,
        model,
        context,
        span_full_row=False,
    ):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.add_css_class("dashboard-card")
        card.set_hexpand(True)
        card.set_halign(Gtk.Align.FILL)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        header.add_css_class("card-header")
        header.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label(label=model.title)
        title.add_css_class("card-title")
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.START)
        title.set_valign(Gtk.Align.CENTER)
        header.append(title)

        badge = Gtk.Label(label=model.status_label)
        badge.set_valign(Gtk.Align.CENTER)
        badge.add_css_class(f"status-badge-{model.status_tone.value}")
        header.append(badge)
        card.append(header)

        reference = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
        )
        reference.add_css_class("dashboard-reference-section")
        description = Gtk.Label(label=model.description)
        description.set_halign(Gtk.Align.START)
        reference.append(description)

        if model.account_number:
            account = Gtk.Label(
                label=f"Особовий рахунок: {model.account_number}"
            )
            account.add_css_class("value-label")
            account.set_halign(Gtk.Align.START)
            reference.append(account)
        if model.account_balance_display:
            balance = Gtk.Label(label=model.account_balance_display)
            balance.add_css_class("value-label")
            balance.set_halign(Gtk.Align.START)
            reference.append(balance)

        card.append(reference)

        calculations = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
        )
        calculations.add_css_class("dashboard-calculations-section")
        calculations.set_margin_top(4)
        for amount in model.amounts:
            self._append_amount(calculations, amount, context)
        card.append(calculations)

        actions = Gtk.FlowBox()
        actions.set_selection_mode(Gtk.SelectionMode.NONE)
        actions.set_column_spacing(6)
        actions.set_row_spacing(6)
        actions.set_margin_top(16)
        actions.add_css_class("dashboard-actions-section")
        card.append(actions)
        for action in model.actions:
            if action.key not in {
                ActionKey.BILLED,
                ActionKey.PAY,
                ActionKey.SKIP,
                ActionKey.CANCEL_SKIP,
                ActionKey.CANCEL_PAYMENT,
            }:
                raise ValueError(
                    f"Unsupported dashboard action: {action.key!r}"
                )
            button = Gtk.Button(label=action.label)
            button.add_css_class(f"btn-{action.tone.value}")
            button.connect(
                "clicked",
                lambda _button, retained=action, service=model.service_key:
                    self._perform_action(retained, period, service),
            )
            actions.append(button)

        if span_full_row:
            card.set_margin_start(3)
            card.set_margin_end(3)
            centered_row = Gtk.Grid()
            centered_row.set_hexpand(True)
            centered_row.set_halign(Gtk.Align.FILL)
            centered_row.set_column_homogeneous(True)
            leading_space = Gtk.Box()
            trailing_space = Gtk.Box()
            centered_row.attach(leading_space, 0, 0, 1, 1)
            centered_row.attach(card, 1, 0, 2, 1)
            centered_row.attach(trailing_space, 3, 0, 1, 1)
            grid.attach(centered_row, 0, row, 2, 1)
        else:
            grid.attach(card, column, row, 1, 1)

    def _append_amount(self, card, model, context):
        amount = model.value
        row = Gtk.Grid()
        row.set_column_spacing(8)
        row.set_column_homogeneous(False)
        row.add_css_class("amount-row")
        if amount is None:
            row.add_css_class("amount-row-unavailable")

        check = Gtk.CheckButton()
        check.set_tooltip_text("Додати суму до підсумку")
        check.set_sensitive(model.selectable and amount is not None)
        row.attach(check, 0, 0, 1, 1)

        title = Gtk.Label(label=f"{model.label}:")
        title.add_css_class("value-label")
        row.attach(title, 1, 0, 1, 1)

        copyable = model.copyable and amount is not None
        copy = None
        if amount is not None:
            copy = Gtk.Button() if copyable else Gtk.Box()
            copy.set_valign(Gtk.Align.CENTER)
            copy.add_css_class("amount-copy-control")
            if not copyable:
                copy.add_css_class("amount-copy-unavailable")
            copy.set_hexpand(True)
            copy.set_halign(Gtk.Align.END)
            copy_content = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=4,
            )
            value = Gtk.Label(label=model.display)
            value.add_css_class("bold-value")
            copy_content.append(value)
            if copyable:
                copy.set_tooltip_text("Копіювати суму")
                copy_icon = Gtk.Image.new_from_icon_name("edit-copy-symbolic")
                copy_icon.add_css_class("amount-copy-icon")
                copy_content.append(copy_icon)
                copy.set_child(copy_content)
                self._set_copy_accessible_label(copy, model.display)
                copy.connect(
                    "clicked",
                    lambda _button, selected=amount, retained_context=context:
                        self._callbacks.copy_retained_amount(selected, retained_context),
                )
            else:
                copy.append(copy_content)
        if model.selectable and amount is not None:
            check.connect(
                "toggled",
                lambda button, group=model.selection_group, selected=amount, retained_context=context:
                    self._amount_toggled(button, group, selected),
            )
            row_click = Gtk.GestureClick()
            row_click.connect(
                "released",
                lambda _gesture, _presses, x, y:
                    self._toggle_amount_row_at_target(
                        row,
                        copy if copyable else None,
                        check,
                        x,
                        y,
                    ),
            )
            row.add_controller(row_click)
        if copy is not None:
            row.attach(copy, 2, 0, 1, 1)
        card.append(row)

    @staticmethod
    def _toggle_amount_row_at_target(row, copy, check, x, y):
        target = row.pick(x, y, Gtk.PickFlags.DEFAULT)
        while target is not None:
            if target is copy or target is check:
                return
            target = target.get_parent()
        check.set_active(not check.get_active())

    @staticmethod
    def _set_copy_accessible_label(copy, display):
        copy.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [f"Копіювати суму: {display}"],
        )

    def _amount_toggled(self, check, group, amount):
        if check.get_active():
            previous = self._selected_checks.get(group)
            if previous is not None and previous is not check:
                previous.set_active(False)
            self._selected_checks[group] = check
            self._selected_amounts[group] = amount
        elif self._selected_checks.get(group) is check:
            self._selected_checks.pop(group, None)
            self._selected_amounts.pop(group, None)

        total = sum(self._selected_amounts.values(), Decimal("0"))
        count = len(self._selected_amounts)
        self._total_label.set_markup(
            f"<b>{self._selection_summary_label}: "
            f"{total:.2f} грн</b>  ({count})"
        )
        self._total_box.set_visible(count > 0)

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
