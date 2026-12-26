"""Dashboard rules both desktops render: amount selection, card commands and copy feedback."""
from collections.abc import Hashable
from dataclasses import dataclass
from decimal import Decimal

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.contract import (
    ActionKey,
    DashboardAction,
    DashboardCard,
    DashboardScreen,
)

QUICK_REPORT_CAPTION = "Швидкий звіт"
DETAILS_CAPTION = "Детально"
CARD_MENU_CAPTION = "Дії картки"
CARD_MENU_GLYPH = "⋯"
SELECT_AMOUNT_HINT = "Додати суму до підсумку"
COPY_AMOUNT_HINT = "Копіювати суму"
AMOUNT_COPIED_HINT = "Скопійовано"
COPY_FEEDBACK_MS = 1500

_CARD_COMMANDS = (ActionKey.BILLED, ActionKey.PAY)
_MENU_COMMANDS = (ActionKey.SKIP, ActionKey.CANCEL_SKIP)


def account_caption(account_number: str) -> str:
    return f"Особовий рахунок: {account_number}"


def copy_amount_label(display: str) -> str:
    """Accessible name of a copy command."""
    return f"{COPY_AMOUNT_HINT}: {display}"


def amount_copied_label(display: str) -> str:
    return f"{AMOUNT_COPIED_HINT}: {display}. Копіювати знову"


def validate_dashboard(screen: DashboardScreen) -> None:
    if screen.selection_policy != "one_per_service":
        raise ValueError(f"Unsupported dashboard selection policy: {screen.selection_policy!r}")
    for card in screen.cards:
        for action in card.actions:
            if action.key not in _CARD_COMMANDS + _MENU_COMMANDS:
                raise ValueError(f"Unsupported dashboard action: {action.key!r}")


def card_commands(card: DashboardCard) -> tuple[DashboardAction, ...]:
    """Commands with a button of their own on the card."""
    return tuple(action for action in card.actions if action.key in _CARD_COMMANDS)


def card_menu(card: DashboardCard) -> tuple[DashboardAction, ...]:
    return tuple(action for action in card.actions if action.key in _MENU_COMMANDS)


def provider_notice_text(notice: ProviderAvailabilityNotice) -> str:
    """State when a provider stops a service and from which month the user can react."""
    lines = [f"«{notice.service_title}» · {notice.provider_name} · припинення з {notice.cutoff_month}"]
    if notice.switch_month is None:
        lines.append("Немає доступного місяця для зміни постачальника.")
    elif notice.switch_month != notice.cutoff_month:
        lines.append(f"Змінити постачальника з {notice.switch_month}")
    if notice.cessation_month is None:
        lines.append("Немає доступного місяця для припинення послуги.")
    elif notice.cessation_month != notice.cutoff_month:
        lines.append(f"Припинити послугу з {notice.cessation_month}")
    return "\n".join(lines)


@dataclass(frozen=True)
class ProviderNoticeCommand:
    caption: str
    # Switch to another provider, or end the service.
    switch: bool


def provider_notice_commands(notice: ProviderAvailabilityNotice) -> tuple[ProviderNoticeCommand, ...]:
    commands = []
    if notice.switch_month is not None:
        commands.append(ProviderNoticeCommand("Змінити постачальника", switch=True))
    if notice.cessation_month is not None:
        commands.append(ProviderNoticeCommand("Припинити послугу", switch=False))
    return tuple(commands)


class AmountSelection[ControlT: Hashable]:
    """At most one selected amount in each group, and their sum."""

    def __init__(self, label: str):
        self._label = label
        self._selected: dict[str, tuple[ControlT, Decimal]] = {}

    def toggle(self, group: str, control: ControlT, amount: Decimal, selected: bool) -> ControlT | None:
        """Record one control's state and return the control it replaces."""
        current = self._selected.get(group)
        if selected:
            self._selected[group] = (control, amount)
            return current[0] if current is not None and current[0] is not control else None
        if current is not None and current[0] is control:
            del self._selected[group]
        return None

    @property
    def count(self) -> int:
        return len(self._selected)

    @property
    def total_text(self) -> str:
        total = sum((amount for _control, amount in self._selected.values()), Decimal(0))
        return f"{self._label}: {total:.2f} грн"
