from dataclasses import replace
from secrets import token_urlsafe

from application.desktop_contract import (
    AccountForm,
    ConflictError,
    DecimalField,
    FieldProblem,
    MutationResult,
    QuantityDefaultsForm,
    RecalculationRequest,
    RefreshTarget,
    SubmitQuantityDefaults,
    TariffForm,
    TariffGroup,
    TextField,
    ValidationError,
)
from application.desktop_support import previous_period
from core.accounts import AccountUpdate
from core.defaults import QuantityDefaultUpdate
from core.period_workflow import PeriodCalculationError
from core.tariff_dates import normalize_effective_date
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

    def tariff_form(self, effective_date=None, account_key=None):
        effective_period = previous_period(self._clock())
        effective_date = effective_date or effective_period + "-01"
        try:
            effective_date = normalize_effective_date(effective_date)
        except ValueError as error:
            raise ValidationError(str(error)) from error
        if effective_date[:7] != effective_period:
            raise ValidationError("Дата тарифу має належати попередньому місяцю")
        settings = self._tariff_settings.list(effective_date)
        fields = tuple(
            DecimalField(
                _tariff_field_key(setting), setting.title, setting.unit,
                setting.value, setting.kind is TariffSettingKind.QUANTITY_DEFAULT,
                True,
            ) for setting in settings
        )
        rate_settings = [item for item in settings if item.kind is TariffSettingKind.RATE]
        rate_fields = tuple(field for field in fields if field.key in {
            _tariff_field_key(item) for item in rate_settings
        })
        quantity_defaults = tuple(field for field in fields if field.key not in {
            _tariff_field_key(item) for item in rate_settings
        })
        groups = tuple(
            TariffGroup(
                key, ", ".join(sorted({item.title.split(" — ")[0] for item in items})),
                tuple(sorted({item.service_key for item in items})),
                tuple(field for field in fields if field.key in {
                    _tariff_field_key(item) for item in items
                }),
            )
            for key, items in _group_settings(rate_settings)
        )
        if account_key is not None:
            selected = next((group for group in groups if group.account_key == account_key), None)
            if selected is None:
                raise ConflictError("Групу тарифів не знайдено")
            return TariffForm(effective_date, selected.fields, (selected,))
        return TariffForm(effective_date, rate_fields, groups, quantity_defaults)

    def quantity_defaults_form(self):
        return QuantityDefaultsForm(tuple(
            DecimalField(
                _tariff_field_key(setting), setting.title, setting.unit,
                setting.value, True, True,
            )
            for setting in self._tariff_settings.list(previous_period(self._clock()) + "-01")
            if setting.kind is TariffSettingKind.QUANTITY_DEFAULT
        ))

    def submit_tariffs(self, command):
        if command.effective_date[:7] != previous_period(self._clock()):
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        settings = tuple(
            setting for setting in self._tariff_settings.list(command.effective_date)
            if setting.kind is TariffSettingKind.RATE
        )
        by_key = {_tariff_field_key(setting): setting for setting in settings}
        if not command.baseline or not set(command.baseline).issubset(by_key):
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        unknown = set(command.values) - set(by_key)
        if unknown:
            raise ValidationError(f"Невідомі поля тарифів: {', '.join(sorted(unknown))}")
        changes = []
        for key in command.baseline:
            setting = by_key[key]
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
        if rate_services and self._tariff_settings.has_charges(
            rate_services, command.effective_date[:7],
        ):
            token = token_urlsafe(24)
            self._confirmations[token] = (
                "tariff_recalculation", command.effective_date, changes, dict(command.baseline),
            )
            return RecalculationRequest(
                token, "Зміна тарифів", "Перерахувати нарахування за попередній місяць за новими тарифами?",
                "Так, перерахувати", "Ні, тільки зберегти",
            )
        self._apply_tariff_changes(command.effective_date, changes, dict(command.baseline))
        return MutationResult("Тарифи збережено", frozenset({RefreshTarget.TARIFFS}))

    def submit_quantity_defaults(self, command: SubmitQuantityDefaults):
        settings = tuple(
            setting for setting in self._tariff_settings.list(
                previous_period(self._clock()) + "-01",
            )
            if setting.kind is TariffSettingKind.QUANTITY_DEFAULT
        )
        by_key = {_tariff_field_key(setting): setting for setting in settings}
        if set(command.baseline) != set(by_key):
            raise ConflictError("Форма обсягів застаріла; оновіть її")
        unknown = set(command.values) - set(by_key)
        if unknown:
            raise ValidationError(f"Невідомі поля обсягів: {', '.join(sorted(unknown))}")
        changes = []
        for key, setting in by_key.items():
            try:
                changes.extend(collect_tariff_setting_changes(((
                    replace(setting, value=command.baseline[key]),
                    command.values.get(key, str(command.baseline[key])),
                ),)))
            except ValueError as error:
                raise ValidationError(str(error), (FieldProblem(key, str(error)),)) from error
        if not changes:
            return MutationResult("Обсяги не змінилися", frozenset({RefreshTarget.TARIFFS}))
        try:
            self._quantity_defaults.save(
                tuple(QuantityDefaultUpdate(setting.service_key, setting.component_key, value)
                      for setting, value in changes),
                expected_values={
                    (setting.service_key, setting.component_key): command.baseline[_tariff_field_key(setting)]
                    for setting, _value in changes
                },
            )
        except ValueError as error:
            raise ConflictError("Не вдалося зберегти обсяги") from error
        return MutationResult("Обсяги збережено", frozenset({RefreshTarget.TARIFFS}))

    def resolve_tariff_recalculation(self, token, recalculate):
        operation = self._confirmations.pop(token, None)
        if operation is None or operation[0] != "tariff_recalculation":
            raise ConflictError("Підтвердження недійсне або вже використане")
        _kind, effective_date, changes, baseline = operation
        result = self._apply_tariff_changes(
            effective_date, changes, baseline,
            requested_recalculation_target=effective_date[:7] if recalculate else None,
        )
        if result is None:
            raise ConflictError("Не вдалося зберегти тарифи")
        if not recalculate:
            notice = "Тарифи збережено без перерахунку"
        elif result.recalculated_services and not result.skipped_services:
            notice = "Тарифи збережено та нарахування за попередній місяць перераховано"
        elif result.recalculated_services:
            notice = "Тарифи збережено; частину нарахувань перераховано"
        else:
            notice = "Тарифи збережено; нарахування не перераховано"
        return MutationResult(notice, frozenset({
            RefreshTarget.TARIFFS, RefreshTarget.DASHBOARD, RefreshTarget.HISTORY,
        }))

    def _apply_tariff_changes(
        self, effective_date, changes, baseline,
        requested_recalculation_target=None,
    ):
        rate_updates = tuple(RateUpdate(
            setting.service_key, setting.component_key, effective_date, value,
        ) for setting, value in changes if setting.kind is TariffSettingKind.RATE)
        default_updates = tuple(QuantityDefaultUpdate(
            setting.service_key, setting.component_key, value,
        ) for setting, value in changes if setting.kind is TariffSettingKind.QUANTITY_DEFAULT)
        try:
            if rate_updates:
                expected_values = {
                    (setting.service_key, setting.component_key): baseline[_tariff_field_key(setting)]
                    for setting, _value in changes
                }
                return self._tariff_workflow.apply(
                    rate_updates, expected_values=expected_values,
                    requested_recalculation_target=requested_recalculation_target,
                )
            elif default_updates:
                self._quantity_defaults.save(default_updates,
                    expected_values={(setting.service_key, setting.component_key): baseline[_tariff_field_key(setting)] for setting, _value in changes})
                return None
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


def _group_settings(settings):
    grouped = {}
    for setting in settings:
        grouped.setdefault(setting.account_key or setting.service_key, []).append(setting)
    return tuple((key, tuple(items)) for key, items in grouped.items())
