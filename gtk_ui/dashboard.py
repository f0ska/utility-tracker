# pyright: reportMissingImports=false
from decimal import Decimal
from typing import Protocol

import gi

from core.households import HouseholdContext

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Graphene, Gsk, Gtk, Pango

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.contract import (
    ActionKey,
    DashboardScreen,
    ReminderTone,
)
from gtk_ui.form_style import action as notice_action
from gtk_ui.form_style import actions as action_area
from gtk_ui.form_style import apply_card_style, card_header, content_card, heading_row


def getting_started_guide(progress, navigate, *, has_active_households):
    guide = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
    guide.append(heading_row(_guide_label("Початок роботи")))
    if progress is None:
        if has_active_households:
            guide.append(_guide_label("Оберіть оселю, щоб побачити її прогрес."))
        else:
            guide.append(_guide_label("Створіть першу оселю, щоб налаштувати послуги й вести нарахування."))
            controls = action_area()
            guide.append(controls)
            notice_action(controls, "Створити оселю", lambda: navigate("household"), "btn-primary")
        return guide

    steps = (
        ("household", "Створіть оселю", "У кожній оселі окремі послуги, лічильники й нарахування.",
         "Керування оселями", True, True),
        ("providers", "Додайте постачальників", "Першого постачальника можна додати під час створення послуги в каталозі.",
         "Постачальники" if progress.providers else "Додати через каталог", progress.providers, True),
        ("catalogue", "Налаштуйте послуги", "Додайте послуги до спільного каталогу та вкажіть їхніх постачальників.",
         "Послуги каталогу", progress.catalogue_services, True),
        ("tariffs", "Додайте тарифи", "Тариф потрібен для фіксованого нарахування або розрахунку за показниками.",
         "Тарифи", progress.tariffs, progress.tariffs_required),
        ("meters", "Встановіть лічильники", "Для розрахунку за показниками потрібен сумісний лічильник у цій оселі.",
         "Лічильники", progress.meters, progress.meters_required),
        ("services", "Підключіть послуги оселі",
         "Створіть особовий рахунок постачальника та прив’язаний до нього платіжний рахунок. "
         "Для щомісячної суми від постачальника тариф і лічильник не потрібні.",
         "Послуги оселі", progress.connections, True),
        ("period", "Внесіть перші нарахування", "Відкрийте форму періоду й збережіть нарахування за послугу.",
         "Відкрити форму періоду", progress.charges, True),
    )
    completed = sum(done for _, _, _, _, done, required in steps if required)
    total = sum(required for _, _, _, _, _, required in steps)
    bar = Gtk.ProgressBar(fraction=completed / total, show_text=True,
                          text=f"Виконано {completed} з {total}")
    guide.append(bar)
    for route, title, description, caption, done, required in steps:
        card = content_card(spacing=8)
        guide.append(card)
        status = "✓ Виконано" if done else "Ще не виконано" if required else "За потреби"
        if done and not required:
            status = "✓ Виконано · за потреби"
        badge = Gtk.Label(label=status)
        badge.add_css_class("status-badge-paid" if done else "status-badge-neutral")
        card.append(card_header(title, badge))
        card.append(_guide_label(description))
        controls = action_area()
        card.append(controls)
        notice_action(controls, caption, lambda target=route: navigate(target))
    return guide


def _guide_label(text):
    label = Gtk.Label(label=text, wrap=True, xalign=0)
    label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    return label


class _CardLayout(Gtk.LayoutManager):
    """Keep desktop pairs while fitting complete cards at constrained widths."""

    def do_get_request_mode(self, widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _children(self, widget):
        children = []
        child = widget.get_first_child()
        while child is not None:
            if child.should_layout():
                children.append(child)
            child = child.get_next_sibling()
        return children

    def _geometry(self, widget, width):
        children = self._children(widget)
        minimum = max((child.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                       for child in children), default=0)
        if width < 0:
            width = minimum * 2 + 24
        columns = 2 if width >= minimum * 2 + 24 else 1
        card_width = (width - 24) // 2 if columns == 2 else width
        row_height = max((child.measure(Gtk.Orientation.VERTICAL, card_width)[1]
                          for child in children), default=0)
        rows = (len(children) + columns - 1) // columns
        height = rows * row_height + max(0, rows - 1) * 24
        return children, columns, card_width, row_height, height

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [child.measure(orientation, -1) for child in self._children(widget)]
            minimum = max((size[0] for size in sizes), default=0)
            natural = max((size[1] for size in sizes), default=0)
            return minimum, natural * 2 + (24 if sizes else 0), -1, -1
        height = self._geometry(widget, for_size)[4]
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        children, columns, card_width, row_height, _ = self._geometry(widget, width)
        rtl = widget.get_direction() == Gtk.TextDirection.RTL
        for index, child in enumerate(children):
            x = (index % columns) * (card_width + 24)
            if columns == 2 and index == len(children) - 1 and len(children) % 2:
                x = (width - card_width) // 2
            if rtl:
                x = width - x - card_width
            point = Graphene.Point()
            point.init(x, (index // columns) * (row_height + 24))
            child.allocate(card_width, row_height, -1, Gsk.Transform().translate(point))


class _CardArea(Gtk.Box):
    def __init__(self):
        super().__init__()
        self.add_css_class("dashboard-cards")
        self.set_layout_manager(_CardLayout())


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

    def copy_retained_amount(self, amount: Decimal, context: HouseholdContext | None) -> bool: ...

    def open_provider_followup(
        self, context: HouseholdContext | None, notice: ProviderAvailabilityNotice, *, switch: bool,
    ) -> None: ...


class GtkDashboard:
    """GTK adapter for the complete dashboard screen."""

    def __init__(
        self,
        workflows: DashboardReader,
        callbacks: DashboardCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._copy_feedback = {}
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
            spacing=24,
        )
        self._box.add_css_class("dashboard-container")
        self._root.set_child(self._box)
        self._root.connect("unmap", lambda _root: self._clear_copy_feedback())

    @property
    def widget(self):
        return self._root

    def show_guide(self, guide, screen: DashboardScreen | None = None):
        self._reset()
        if screen is not None:
            self._utility = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
            self._append_reminders(screen)
            self._append_provider_notices(screen)
            if self._utility.get_first_child() is not None:
                self._box.append(self._utility)
        self._box.append(guide)

    def _reset(self):
        self._clear_copy_feedback()
        self._clear_container(self._box)
        self._selected_amounts = {}
        self._selected_checks = {}

    def refresh(self, screen: DashboardScreen | None = None):
        self._reset()
        if screen is None:
            screen = self._workflows.dashboard()
        if screen.selection_policy != "one_per_service":
            raise ValueError(
                f"Unsupported dashboard selection policy: "
                f"{screen.selection_policy!r}"
            )
        self._selection_summary_label = screen.selection_summary_label

        self._utility = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self._box.append(self._utility)
        self._append_header(screen)
        self._append_reminders(screen)
        self._append_provider_notices(screen)
        self._append_selection_total()

        if screen.empty_message:
            empty = Gtk.Label(label=screen.empty_message, wrap=True, xalign=0)
            empty.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            empty.set_width_chars(1)
            self._box.append(empty)
            return
        cards = _CardArea()
        self._box.append(cards)
        for card_model in screen.cards:
            self._append_card(cards, screen.period, card_model, screen.context)

    def _append_provider_notices(self, screen: DashboardScreen):
        for notice in screen.provider_notices:
            container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            container.add_css_class("reminder-banner")
            message = f"«{notice.service_title}» · {notice.provider_name} · припинення з {notice.cutoff_month}"
            switch = notice.switch_month
            cessation = notice.cessation_month
            if switch is None:
                message += "\nНемає доступного місяця для зміни постачальника."
            elif switch != notice.cutoff_month:
                message += f"\nЗмінити постачальника з {switch}"
            if cessation is None:
                message += "\nНемає доступного місяця для припинення послуги."
            elif cessation != notice.cutoff_month:
                message += f"\nПрипинити послугу з {cessation}"
            caption = Gtk.Label(label=message, wrap=True, xalign=0)
            caption.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            container.append(caption)
            if switch is not None or cessation is not None:
                controls = action_area()
                container.append(controls)
                if switch is not None:
                    notice_action(controls, "Змінити постачальника",
                                  lambda item=notice: self._callbacks.open_provider_followup(screen.context, item, switch=True))
                if cessation is not None:
                    notice_action(controls, "Припинити послугу",
                                  lambda item=notice: self._callbacks.open_provider_followup(screen.context, item, switch=False),
                                  "btn-danger")
            self._utility.append(container)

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
            title.set_wrap(True)
            title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            title.set_width_chars(1)
            title.set_halign(Gtk.Align.START)
            title.add_css_class("banner-title")
            banner.append(title)

            message = Gtk.Label(label=reminder.message)
            message.set_wrap(True)
            message.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            message.set_width_chars(1)
            message.set_halign(Gtk.Align.START)
            banner.append(message)
            self._utility.append(banner)

    def _append_selection_total(self):
        self._total_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
        )
        self._total_box.add_css_class("selection-total")
        apply_card_style(self._total_box)
        self._total_box.set_halign(Gtk.Align.FILL)
        self._total_label = Gtk.Label()
        self._total_label.set_wrap(True)
        self._total_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._total_label.set_width_chars(1)
        self._total_label.set_halign(Gtk.Align.START)
        self._total_label.set_hexpand(True)
        self._total_box.append(self._total_label)
        self._total_box.set_visible(False)
        self._utility.append(self._total_box)

    def _append_header(self, screen):
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        title_box.set_valign(Gtk.Align.CENTER)

        period_label = Gtk.Label(label=screen.title)
        period_label.set_wrap(True)
        period_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        period_label.set_width_chars(1)
        period_label.set_halign(Gtk.Align.START)
        period_label.set_valign(Gtk.Align.CENTER)
        period_label.add_css_class("dashboard-section-title")
        period_label.set_hexpand(True)

        commands = action_area()
        commands.set_margin_top(0)
        if screen.show_quick_report:
            report = Gtk.Button(label="Швидкий звіт")
            report.add_css_class("btn-secondary")
            report.set_valign(Gtk.Align.CENTER)
            report.connect(
                "clicked",
                lambda _button, period=screen.period, context=screen.context:
                    self._callbacks.open_retained_quick_report(period, context),
            )
            commands.append(report)

        if screen.show_details:
            details = Gtk.Button(label="Детально")
            details.add_css_class("btn-secondary")
            details.set_valign(Gtk.Align.CENTER)
            details.connect(
                "clicked",
                lambda _button, period=screen.period, context=screen.context:
                    self._callbacks.open_retained_dashboard_details(period, context),
            )
            commands.append(details)

        self._utility.prepend(heading_row(period_label, commands))

    def _perform_action(self, action, period, service):
        retained = getattr(self._callbacks, 'perform_retained_dashboard_action', None)
        if retained is not None and action.command is not None:
            retained(action.command)
        else:
            self._callbacks.perform_dashboard_action(action.key, period, service)

    def _append_card(
        self,
        cards,
        period,
        model,
        context,
    ):
        card = content_card()
        card.add_css_class("dashboard-card")
        card.set_hexpand(True)
        card.set_halign(Gtk.Align.FILL)

        badge = Gtk.Label(label=model.status_label)
        badge.add_css_class(f"status-badge-{model.status_tone.value}")
        card.append(card_header(model.title, badge))

        reference = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
        )
        reference.add_css_class("dashboard-reference-section")
        description = Gtk.Label(label=model.description)
        description.set_wrap(True)
        description.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        description.set_width_chars(1)
        description.set_halign(Gtk.Align.START)
        reference.append(description)

        if model.account_number:
            account = Gtk.Label(
                label=f"Особовий рахунок: {model.account_number}"
            )
            account.set_wrap(True)
            account.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            account.set_width_chars(1)
            account.add_css_class("value-label")
            account.set_halign(Gtk.Align.START)
            reference.append(account)
        if model.account_balance_display:
            balance = Gtk.Label(label=model.account_balance_display)
            balance.set_wrap(True)
            balance.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            balance.set_width_chars(1)
            balance.add_css_class("value-label")
            balance.set_halign(Gtk.Align.START)
            reference.append(balance)

        card.append(reference)

        calculations = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
        )
        calculations.add_css_class("dashboard-calculations-section")
        calculations.set_margin_top(4)
        for amount in model.amounts:
            self._append_amount(calculations, amount, context)
        card.append(calculations)

        actions = action_area()
        actions.set_margin_top(0)
        actions.add_css_class("dashboard-actions-section")
        card.append(actions)
        menu_items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        popover = Gtk.Popover(child=menu_items, halign=Gtk.Align.END)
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
            if action.key is ActionKey.PAY:
                button.add_css_class("btn-primary")
                actions.append(button)
            elif action.key is ActionKey.BILLED:
                button.add_css_class("btn-secondary")
                actions.append(button)
            else:
                button.add_css_class("flat")
                button.get_child().set_xalign(0)
                menu_items.append(button)
            button.connect(
                "clicked",
                self._activate_card_action,
                action,
                period,
                model.service_key,
            )

        if menu_items.get_first_child() is not None:
            menu = Gtk.MenuButton(child=Gtk.Label(label="⋯"), popover=popover)
            menu.add_css_class("dashboard-overflow")
            menu.set_tooltip_text("Дії картки")
            menu.update_property([Gtk.AccessibleProperty.LABEL], ["Дії картки"])
            actions.append(menu)

        cards.append(card)

    def _activate_card_action(self, button, action, period, service):
        popover = button.get_ancestor(Gtk.Popover)
        if popover is not None:
            popover.popdown()
        self._perform_action(action, period, service)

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
        check.add_css_class("amount-selection-control")
        check.set_hexpand(True)
        check.set_halign(Gtk.Align.FILL)

        title = Gtk.Label(label=f"{model.label}:")
        title.set_xalign(0)
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_width_chars(1)
        title.add_css_class("value-label")
        check.set_child(title)
        row.attach(check, 0, 0, 2, 1)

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
                copy_icon.set_pixel_size(16)
                copy_icon.add_css_class("amount-copy-icon")
                copy_content.append(copy_icon)
                copy.set_child(copy_content)
                self._set_copy_accessible_label(copy, model.display)
                copy.connect(
                    "clicked",
                    lambda button, selected=amount, retained_context=context,
                    icon=copy_icon, display=model.display:
                        self._copy_amount(button, icon, display, selected, retained_context),
                )
            else:
                copy.append(copy_content)
        if model.selectable and amount is not None:
            check.connect(
                "toggled",
                lambda button, group=model.selection_group, selected=amount, retained_context=context:
                    self._amount_toggled(button, group, selected),
            )
        if copy is not None:
            row.attach(copy, 2, 0, 1, 1)
        card.append(row)

    def _restore_copy_feedback(self, button, icon, display):
        button.remove_css_class("amount-copied")
        icon.set_from_icon_name("edit-copy-symbolic")
        button.set_tooltip_text("Копіювати суму")
        self._set_copy_accessible_label(button, display)

    def _cancel_copy_feedback(self, button):
        pending = self._copy_feedback.pop(button, None)
        if pending is not None:
            source, icon, display = pending
            GLib.source_remove(source)
            self._restore_copy_feedback(button, icon, display)

    def _clear_copy_feedback(self):
        for button in list(self._copy_feedback):
            self._cancel_copy_feedback(button)

    def _copy_amount(self, button, icon, display, amount, context):
        self._cancel_copy_feedback(button)
        copied = self._callbacks.copy_retained_amount(amount, context)
        if copied is not True or not button.is_ancestor(self._root):
            return
        button.add_css_class("amount-copied")
        icon.set_from_icon_name("object-select-symbolic")
        button.set_tooltip_text("Скопійовано")
        button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [f"Скопійовано: {display}. Копіювати знову"],
        )

        def expire():
            self._copy_feedback.pop(button, None)
            self._restore_copy_feedback(button, icon, display)
            return GLib.SOURCE_REMOVE

        source = GLib.timeout_add(1500, expire)
        self._copy_feedback[button] = (source, icon, display)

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
