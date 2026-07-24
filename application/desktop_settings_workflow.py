from dataclasses import replace
from secrets import token_urlsafe

from application.desktop_contract import (
    AccountForm,
    ConflictError,
    DecimalField,
    FieldProblem,
    MutationResult,
    RecalculationRequest,
    RefreshTarget,
    TariffForm,
    TextField,
    ValidationError,
)
from core.accounts import AccountUpdate
from core.defaults import QuantityDefaultUpdate
from core.period_workflow import PeriodCalculationError
from core.tariff_settings import TariffSettingKind, collect_tariff_setting_changes
from core.tariff_workflow import RateUpdate


class DesktopSettingsWorkflow:
    """Tariff and account settings mutations, including tariff confirmation."""

    def __init__(self, tariff_settings, tariff_workflow, quantity_defaults, accounts, clock):
        self._tariff_settings = tariff_settings
        self._tariff_workflow = tariff_workflow
        self._quantity_defaults = quantity_defaults
        self._accounts = accounts
        self._clock = clock
        self._confirmations = {}

    def cancel_confirmation(self, token):
        self._confirmations.pop(token, None)

    def tariff_form(self):
        effective_period = self._clock().strftime("%Y-%m")
        settings = self._tariff_settings.list(effective_period)
        return TariffForm(effective_period, tuple(
            DecimalField(
                _tariff_field_key(setting), setting.title, setting.unit,
                setting.value, setting.kind is TariffSettingKind.QUANTITY_DEFAULT,
                True,
            ) for setting in settings
        ))

    def submit_tariffs(self, command):
        settings = self._tariff_settings.list(command.effective_period)
        by_key = {_tariff_field_key(setting): setting for setting in settings}
        if set(command.baseline) != set(by_key):
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        unknown = set(command.values) - set(by_key)
        if unknown:
            raise ValidationError(f"Невідомі поля тарифів: {', '.join(sorted(unknown))}")
        changes = []
        for key, setting in by_key.items():
            baseline = command.baseline[key]
            raw = command.values.get(key, "" if baseline is None else str(baseline))
            try:
                changes.extend(collect_tariff_setting_changes(((replace(setting, value=baseline), raw),)))
            except ValueError as error:
                raise ValidationError(str(error), (FieldProblem(key, str(error)),)) from error
        if not changes:
            return MutationResult("Тарифи не змінилися", frozenset({RefreshTarget.TARIFFS}))
        owners = {setting.owner for setting, _value in changes}
        if len(owners) != 1:
            raise ConflictError("Зміни тарифів різних типів потрібно зберегти окремо")
        changes = tuple(changes)
        rate_services = {setting.service_key for setting, _value in changes if setting.kind is TariffSettingKind.RATE}
        if rate_services and self._tariff_settings.has_charges(rate_services):
            token = token_urlsafe(24)
            self._confirmations[token] = (
                "tariff_recalculation", command.effective_period, changes, dict(command.baseline),
            )
            return RecalculationRequest(
                token, "Зміна тарифів", "Перерахувати історичні нарахування за новими тарифами?",
                "Так, перерахувати", "Ні, тільки зберегти",
            )
        self._apply_tariff_changes(command.effective_period, changes, dict(command.baseline), recalculate=False)
        return MutationResult("Тарифи збережено", frozenset({RefreshTarget.TARIFFS}))

    def resolve_tariff_recalculation(self, token, recalculate):
        operation = self._confirmations.pop(token, None)
        if operation is None or operation[0] != "tariff_recalculation":
            raise ConflictError("Підтвердження недійсне або вже використане")
        _kind, effective_period, changes, baseline = operation
        self._apply_tariff_changes(effective_period, changes, baseline, recalculate=recalculate)
        notice = ("Тарифи збережено та історичні нарахування перераховано"
                  if recalculate else "Тарифи збережено без перерахунку")
        return MutationResult(notice, frozenset({
            RefreshTarget.TARIFFS, RefreshTarget.DASHBOARD, RefreshTarget.HISTORY,
        }))

    def _apply_tariff_changes(self, effective_period, changes, baseline, recalculate):
        rate_updates = tuple(RateUpdate(
            setting.service_key, setting.component_key, effective_period, value,
        ) for setting, value in changes if setting.kind is TariffSettingKind.RATE)
        default_updates = tuple(QuantityDefaultUpdate(
            setting.service_key, setting.component_key, value,
        ) for setting, value in changes if setting.kind is TariffSettingKind.QUANTITY_DEFAULT)
        try:
            if rate_updates:
                self._tariff_workflow.apply(rate_updates, recalculate_charges=recalculate,
                    expected_values={(setting.service_key, setting.component_key): baseline[_tariff_field_key(setting)] for setting, _value in changes})
            elif default_updates:
                self._quantity_defaults.save(default_updates,
                    expected_values={(setting.service_key, setting.component_key): baseline[_tariff_field_key(setting)] for setting, _value in changes})
        except (PeriodCalculationError, ValueError) as error:
            raise ConflictError("Не вдалося зберегти тарифи") from error

    def account_form(self):
        return AccountForm(tuple(TextField(
            f"account.{account.key}", account.title, account.account_number, account.key,
        ) for account in self._accounts.list()))

    def submit_accounts(self, command):
        current = self._accounts.list()
        by_field = {f"account.{account.key}": account for account in current}
        if set(command.baseline) != set(by_field):
            raise ConflictError("Форма особових рахунків застаріла; оновіть її")
        unknown = set(command.values) - set(by_field)
        if unknown:
            raise ValidationError(f"Невідомі поля рахунків: {', '.join(sorted(unknown))}")
        updates = tuple(AccountUpdate(account.key, command.values.get(
            field_key, command.baseline[field_key],
        )) for field_key, account in by_field.items() if command.values.get(
            field_key, command.baseline[field_key],
        ).strip() != command.baseline[field_key].strip())
        if not updates:
            return MutationResult("Особові рахунки не змінилися", frozenset({RefreshTarget.ACCOUNTS}))
        try:
            self._accounts.save(updates, expected_values={
                update.key: command.baseline[f"account.{update.key}"] for update in updates
            })
        except ValueError as error:
            raise ConflictError("Не вдалося зберегти особові рахунки") from error
        return MutationResult("Особові рахунки збережено", frozenset({
            RefreshTarget.ACCOUNTS, RefreshTarget.DASHBOARD, RefreshTarget.DETAILS,
        }))


def _tariff_field_key(setting):
    return f"tariff.{setting.kind.value}.{setting.service_key}.{setting.component_key}"
