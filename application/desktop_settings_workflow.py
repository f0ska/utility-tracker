from dataclasses import replace
from decimal import Decimal, InvalidOperation
from secrets import token_urlsafe

from application.desktop_contract import (
    AccountForm,
    ConflictError,
    DecimalField,
    FieldProblem,
    LegacySubmitTariffs,
    MutationResult,
    QuantityDefaultsForm,
    RecalculationRequest,
    RefreshTarget,
    SubmitQuantityDefaults,
    TariffForm,
    TariffGroup,
    TariffRefreshContext,
    TextField,
    ValidationError,
)
from application.desktop_household_contract import HouseholdDefaultsForm, SharedPlanForm
from application.desktop_support import previous_period
from core.accounts import AccountUpdate
from core.defaults import QuantityDefaultUpdate
from core.households import HouseholdConflictError
from core.period_workflow import PeriodCalculationError
from core.tariff_dates import normalize_effective_date
from core.tariff_settings import TariffSettingKind, collect_tariff_setting_changes
from core.tariff_workflow import RateUpdate, plan_tariff_month


class DesktopSettingsWorkflow:
    """Tariff and account settings mutations, including tariff confirmation."""

    def __init__(self, tariff_settings, tariff_workflow, quantity_defaults, accounts, clock):
        self._tariff_settings = tariff_settings
        self._tariff_workflow = tariff_workflow
        self._quantity_defaults = quantity_defaults
        self._accounts = accounts
        self._clock = clock
        self._confirmations = {}

    def invalidate_confirmations(self):
        self._confirmations.clear()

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
            selected_settings = tuple(
                setting for setting in rate_settings
                if setting.account_key == account_key
            )
            snapshots = self._tariff_settings.month_snapshots(
                effective_date, selected_settings,
            )
            return TariffForm(
                effective_date, selected.fields, (selected,), (), account_key,
                { _tariff_field_key(setting): snapshots[(setting.service_key, setting.component_key)]
                  for setting in selected_settings },
            )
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
        if isinstance(command, LegacySubmitTariffs):
            return self._submit_legacy_tariffs(command)
        if not command.account_key:
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        settings = tuple(
            setting for setting in self._tariff_settings.list(command.effective_date)
            if setting.kind is TariffSettingKind.RATE
        )
        by_key = {_tariff_field_key(setting): setting for setting in settings}
        owned = tuple(
            _tariff_field_key(setting) for setting in settings
            if setting.account_key == command.account_key
        )
        if tuple(command.field_keys) != owned or set(command.values) != set(owned):
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        if set(command.baseline) != set(owned) or set(command.snapshots) != set(owned):
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        unknown = set(command.values) - set(by_key)
        if unknown:
            raise ValidationError(f"Невідомі поля тарифів: {', '.join(sorted(unknown))}")
        changes = []
        for key in command.field_keys:
            setting = by_key[key]
            raw = command.values[key]
            try:
                desired = _parse_tariff_value(setting, raw)
            except ValueError as error:
                raise ValidationError(str(error), (FieldProblem(key, str(error)),)) from error
            changes.append((setting, desired))
        if not all(hasattr(command.snapshots[key], "rows") for key in command.field_keys):
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        changed = tuple(
            (setting, desired) for setting, desired in changes
            if plan_tariff_month(command.snapshots[_tariff_field_key(setting)], command.effective_date, desired).changed
        )
        if not changed:
            self._apply_tariff_changes(
                command.effective_date, tuple(changes), dict(command.baseline),
                dict(command.snapshots),
            )
            return MutationResult("Тарифи не змінилися", frozenset({RefreshTarget.TARIFFS}),
                                  self._tariff_refresh_context(command.account_key, command.effective_date))
        owners = {setting.owner for setting, _value in changes}
        if len(owners) != 1:
            raise ConflictError("Зміни тарифів різних типів потрібно зберегти окремо")
        changes = tuple(changes)
        rate_services = {setting.service_key for setting, _value in changed if setting.kind is TariffSettingKind.RATE}
        if rate_services and self._tariff_settings.has_charges(
            rate_services, command.effective_date[:7],
        ):
            token = token_urlsafe(24)
            self._confirmations[token] = (
                "tariff_recalculation", command.account_key, command.effective_date, changes, dict(command.baseline), dict(command.snapshots),
            )
            return RecalculationRequest(
                token, "Зміна тарифів", "Перерахувати нарахування за попередній місяць за новими тарифами?",
                "Так, перерахувати", "Ні, тільки зберегти",
            )
        self._apply_tariff_changes(command.effective_date, changes, dict(command.baseline), dict(command.snapshots))
        return MutationResult("Тарифи збережено", frozenset({RefreshTarget.TARIFFS}),
                              self._tariff_refresh_context(command.account_key, command.effective_date))

    def _submit_legacy_tariffs(self, command):
        """Compatibility for overview callers; editable group forms use snapshots."""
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
            try:
                changes.extend(collect_tariff_setting_changes((
                    (replace(setting, value=command.baseline[key]), command.values.get(
                        key, "" if key in command.values else ("" if command.baseline[key] is None else str(command.baseline[key])),
                    )),
                )))
            except ValueError as error:
                raise ValidationError(str(error), (FieldProblem(key, str(error)),)) from error
        if not changes:
            return MutationResult("Тарифи не змінилися", frozenset({RefreshTarget.TARIFFS}))
        rate_services = {setting.service_key for setting, _value in changes}
        if self._tariff_settings.has_charges(rate_services, command.effective_date[:7]):
            token = token_urlsafe(24)
            self._confirmations[token] = (
                "tariff_recalculation", "", command.effective_date, tuple(changes),
                dict(command.baseline), None,
            )
            return RecalculationRequest(
                token, "Зміна тарифів", "Перерахувати нарахування за попередній місяць за новими тарифами?",
                "Так, перерахувати", "Ні, тільки зберегти",
            )
        self._apply_tariff_changes(command.effective_date, tuple(changes), dict(command.baseline))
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
        _kind, account_key, effective_date, changes, baseline, snapshots = operation
        result = self._apply_tariff_changes(
            effective_date, changes, baseline, snapshots,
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
        context = self._tariff_refresh_context(account_key, effective_date)
        return MutationResult(notice, frozenset({
            RefreshTarget.TARIFFS, RefreshTarget.DASHBOARD, RefreshTarget.HISTORY,
        }), context)

    def _tariff_refresh_context(self, account_key, effective_date):
        if account_key and effective_date[:7] == previous_period(self._clock()):
            return TariffRefreshContext(account_key, effective_date)
        return None

    def _apply_tariff_changes(
        self, effective_date, changes, baseline, snapshots=None,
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
                    expected_snapshots={
                        (setting.service_key, setting.component_key): snapshots[_tariff_field_key(setting)]
                        for setting, _value in changes
                    } if snapshots is not None else None,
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


def _parse_tariff_value(setting, raw):
    text = raw.strip()
    if not text:
        return None
    try:
        value = Decimal(text.replace(",", "."))
    except InvalidOperation as error:
        raise ValueError(f"Некоректне значення: {setting.title}") from error
    if not value.is_finite() or value < 0:
        raise ValueError(f"Некоректне значення: {setting.title}")
    return value





class DesktopHouseholdSettingsWorkflow:
    """Shared-plan previews retain initiating context and show every consumer."""
    def __init__(self, selection, storage, tariffs):
        self.selection = selection
        self.storage = storage
        self.tariffs = tariffs
        self._previews = {}

    def invalidate_confirmations(self):
        for token in self._previews:
            self.tariffs.cancel(token)
        self._previews.clear()

    def _plan_context(self, context):
        if context != self.selection.context:
            raise HouseholdConflictError('Workspace selection changed; reopen the form')

    def plan_form(self, plan_id):
        self._plan_context(self.selection.context)
        return SharedPlanForm(self.selection.context, self.storage.get_plan(plan_id))

    def preview_plan(self, form, edits):
        self._plan_context(form.context)
        preview = self.tariffs.preview(form.context, form.plan.plan_id, form.plan.revision, edits)
        self._previews[preview.token] = preview
        return preview

    def confirm_plan(self, preview, correct_all=False):
        self._plan_context(preview.context)
        return self.tariffs.confirm(preview.context, preview.token, correct_all)

    def cancel_plan(self, preview):
        self._plan_context(preview.context)
        self.tariffs.cancel(preview.token)

    def copy_plan(self, form, name):
        self._plan_context(form.context)
        return self.storage.copy_plan(form.plan.plan_id, name, form.plan.revision)

    def defaults_form(self, service_id):
        household = self.selection.require_context(self.selection.context)
        revision, values = self.storage.quantity_defaults(household, service_id)
        return HouseholdDefaultsForm(self.selection.context, service_id, revision, values)

    def submit_defaults(self, form, values):
        household = self.selection.require_context(form.context)
        self.storage.save_quantity_defaults(household, form.service_id, form.expected_revision, values)
