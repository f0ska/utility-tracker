from typing import Protocol

from application import ActionKey


class DashboardActionHost(Protocol):
    def on_enter_billed_clicked(self, period: str, service_key: str) -> None: ...

    def on_pay_clicked(self, period: str, service_key: str) -> None: ...

    def on_skip_clicked(self, period: str, service_key: str) -> None: ...

    def on_cancel_skip_clicked(self, period: str, service_key: str) -> None: ...

    def on_cancel_payment_clicked(self, period: str, service_key: str) -> None: ...


def apply_dashboard_action(
    host: DashboardActionHost,
    key: ActionKey,
    period: str,
    service_key: str,
) -> None:
    handlers = {
        ActionKey.BILLED: host.on_enter_billed_clicked,
        ActionKey.PAY: host.on_pay_clicked,
        ActionKey.SKIP: host.on_skip_clicked,
        ActionKey.CANCEL_SKIP: host.on_cancel_skip_clicked,
        ActionKey.CANCEL_PAYMENT: host.on_cancel_payment_clicked,
    }
    try:
        handler = handlers[key]
    except KeyError as error:
        raise ValueError(
            f"Unsupported dashboard action: {key!r}"
        ) from error
    handler(period, service_key)
