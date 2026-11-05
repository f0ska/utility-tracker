from dataclasses import replace
from decimal import Decimal

from application.desktop_contract import (
    ActionKey,
    ActionTone,
    ConflictError,
    DashboardAccountSummary,
    DashboardAction,
    DashboardAmount,
    DashboardCard,
    DashboardGroup,
    DashboardReminder,
    DashboardScreen,
    DataRow,
    DataTable,
    DesktopActionCommand,
    DetailsScreen,
    ExportArtifact,
    ExportForm,
    FieldProblem,
    HistoryAction,
    HistoryFactRow,
    HistoryFilter,
    HistoryFilterChoice,
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
    NotFoundError,
    QuickReportScreen,
    ReminderTone,
    RowRole,
    StatusTone,
    UtilityDetailsTab,
    ValidationError,
)
from application.desktop_support import payment_due_date
from constants import UKR_MONTHS
from core.households import HouseholdError, validate_month
from core.period_workflow import CalculationDetailsStatus
from core.reminders import Reminder, ReminderKind
from core.settlement import AccountPeriodSettlementView, SettlementStatus
from presentation.quick_report import build_quick_report


class DesktopReadWorkflow:
    """Read-side projections and exports for the desktop application."""

    def __init__(self, period_reader, account_ledger, export_builder, clock, context=None):
        self._period_reader = period_reader
        self._account_ledger = account_ledger
        self._export_builder = export_builder
        self._clock = clock
        self.context = context

    def dashboard(self):
        now = self._clock()
        current_period = now.strftime("%Y-%m")
        periods = self._period_reader.list_periods()
        period = current_period if current_period in periods else (
            periods[0] if periods else current_period
        )
        details = self._period_reader.get_period_details(period) if periods else None
        utilities = self._period_reader.get_utilities(period) if details else ()
        settlements = {
            account_key: self._account_ledger.get(account_key)
            for account_key in {utility.account_key for utility in utilities}
        }
        reminder_items = list(self._period_reader.get_reminders(now))
        if now.day >= 15 and self._account_ledger.has_outstanding_before(current_period):
            reminder_items.append(Reminder(
                kind=ReminderKind.PAYMENT_DUE,
                title="Наближається термін оплати (до 20 числа)!",
                message=(
                    "У вас є неоплачені комунальні послуги "
                    "за попередні періоди."
                ),
            ))
        reminders = tuple(
            DashboardReminder(
                item.title, item.message,
                ReminderTone.WARNING if item.kind is ReminderKind.READINGS_MISSING
                else ReminderTone.INFO,
            )
            for item in reminder_items
        )
        household = bool(self.context and self.context.household_id)
        snapshot = self._account_ledger.history_snapshot() if household else None
        classified = {(c.month, c.service_id): c for c in snapshot.charges} if snapshot else {}
        account_settlements = {account.account_id: account.settlement for account in snapshot.accounts} if snapshot else {}
        screen = DashboardScreen(
            period=period,
            title=f"Поточний стан на {_period_name(period)}",
            reminders=reminders,
            cards=tuple(
                _household_dashboard_card(utility, classified[(period, utility.key)], snapshot.facts, self.context, next(item for item in account_settlements[classified[(period, utility.key)].account_id].periods if item.period == period), account_settlements[classified[(period, utility.key)].account_id], now) if snapshot is not None else _dashboard_card(
                    utility,
                    next((
                        item for item in settlements[utility.account_key].periods
                        if item.period == period
                    ), None),
                    settlements[utility.account_key],
                    now,
                    self.context,
                )
                for utility in utilities
            ),
            show_quick_report=bool(
                details and any(utility.readings for utility in details.utilities)
            ),
            show_details=details is not None,
            empty_message=(
                None if details else "Немає даних за цей період. Скористайтеся "
                "кнопкою «+ Показники» в бічній панелі ліворуч!"
            ),
            selection_policy="one_per_service",
            selection_summary_label="Обрано до оплати",
            context=self.context,
        )

        if snapshot is not None:
            cards = []
            grouped = {}
            for card in screen.cards:
                charge = classified[(period, card.service_key)]
                cards.append(card)
                grouped.setdefault(charge.service_type_id, []).append(card)
            titles = dict(snapshot.service_types)
            screen = replace(screen, cards=tuple(cards), groups=tuple(
                DashboardGroup(key, titles.get(key, 'Невідомий тип послуги'), tuple(sorted(value, key=lambda c: (c.provider_id or '', c.account_id or ''))))
                for key, value in grouped.items()), accounts=_account_summaries(snapshot))
        return screen

    def history(self, filters=None):
        filters = filters or HistoryFilter()
        _validate_history_dates(filters)
        if self.context and self.context.household_id:
            return self._household_history(filters)
        if any((filters.account_id, filters.provider_id, filters.service_type_id, filters.unknown_provider, filters.unknown_type)):
            raise ValidationError('Фільтри оселі недоступні в попередньому режимі', (FieldProblem('history.account_id', 'Оберіть оселю'),))

        periods = tuple(d for d in self._period_reader.list_period_details() if _history_month_matches(d.period, filters))
        account_keys = {
            utility.account_key or utility.service_key
            for details in periods for utility in details.utilities
        }
        settlements = {
            account_key: self._account_ledger.get(account_key)
            for account_key in account_keys
        }
        return HistoryScreen(
            title="Історія платежів та показників",
            periods=tuple(_history_period(details, settlements, self.context) for details in periods),
            empty_message=None if periods else "Історія порожня.",
            export_label="Експорт повного діапазону",
            context=self.context, filters=filters,
            filter_explanation="У попередньому режимі доступний лише фільтр облікового місяця",
        )

    def _household_history(self, filters):
        snapshot = self._account_ledger.history_snapshot()
        accounts = {a.account_id: a for a in snapshot.accounts}
        providers, types = dict(snapshot.providers), dict(snapshot.service_types)
        available_providers = {c.provider_id for c in snapshot.charges} | {a.provider_id for a in snapshot.accounts}
        available_types = {c.service_type_id for c in snapshot.charges}
        for field, value, available in (
            ('account_id', filters.account_id, accounts),
            ('provider_id', filters.provider_id, available_providers),
            ('service_type_id', filters.service_type_id, available_types),
        ):
            if value is not None and value not in available:
                raise ValidationError('Недоступний фільтр історії', (FieldProblem('history.' + field, 'Оберіть доступне значення'),))
        def matches(account, provider, type_ids):
            return ((filters.account_id is None or account == filters.account_id)
                    and (filters.provider_id is None or provider == filters.provider_id)
                    and (not filters.unknown_provider or provider is None)
                    and (filters.service_type_id is None or filters.service_type_id in type_ids)
                    and (not filters.unknown_type or None in type_ids))
        charges = tuple(c for c in snapshot.charges if _history_month_matches(c.month, filters)
                        and matches(c.account_id, c.provider_id, {c.service_type_id}))
        source_charges = {(c.month, c.service_id): c for c in snapshot.charges}
        facts = []
        for fact in snapshot.facts:
            if not _history_month_matches(fact.effective_month, filters):
                continue
            source = source_charges.get((fact.source_month, fact.service_id))
            membership = {c.service_type_id for c in snapshot.charges if c.account_id == fact.account_id and c.month == fact.effective_month} or {None}
            provider = source.provider_id if source else accounts[fact.account_id].provider_id
            type_ids = {source.service_type_id} if source else membership
            if not matches(fact.account_id, provider, type_ids):
                continue
            explanation = ('Оплата конкретного збереженого нарахування' if source else
                           'Факт усього рахунку; без розподілу за послугами: ' + ', '.join(sorted(types.get(t, 'Невідомий / непризначений тип') for t in type_ids)))
            title = _history_account_title(accounts[fact.account_id])
            facts.append(HistoryFactRow(fact, title, 'Оплата' if fact.kind == 'payment' else 'Коригування',
                                       _money_text(fact.amount), explanation, 'Сторновано' if fact.reversal else 'Дійсний', fact.reversal is None))
            if fact.reversal:
                facts.append(HistoryFactRow(fact, title, 'Сторнування', _money_text(-fact.amount), explanation,
                                           fact.reversal.reason, False, True))
        saved = {d.period: d for d in self._period_reader.list_period_details()}
        unfiltered_identity = (filters.account_id is None and filters.provider_id is None
                               and filters.service_type_id is None and not filters.unknown_provider
                               and not filters.unknown_type)
        saved_months = {month for month in saved if _history_month_matches(month, filters)} if unfiltered_identity else set()
        months = sorted({c.month for c in charges} | {f.fact.effective_month for f in facts} | saved_months, reverse=True)
        periods = []
        for month in months:
            month_charges = tuple(c for c in charges if c.month == month)
            month_facts = tuple(f for f in facts if f.fact.effective_month == month)
            selected_accounts = {c.account_id for c in month_charges} | {f.fact.account_id for f in month_facts}
            paid = sum((fact.amount for fact in snapshot.facts
                        if fact.account_id in selected_accounts and fact.effective_month == month
                        and fact.kind == 'payment' and fact.reversal is None), Decimal(0))
            base = _history_period(saved[month], {key: a.settlement for key, a in accounts.items()}, self.context) if month in saved else None
            services = ()
            if base:
                selected_services = {c.service_id for c in month_charges}
                details = replace(saved[month], utilities=tuple(u for u in saved[month].utilities if u.service_key in selected_services))
                services = _history_period(details, {key: a.settlement for key, a in accounts.items()}, self.context).services
            periods.append(HistoryPeriod(month, _period_name(month), _money_text(paid), services,
                                         base.actions if base else (), self.context, month_charges, month_facts,
                                         'Деталі містять повний збережений період' if base else 'Немає збереженого періоду; доступні лише фінансові факти'))
        all_choice = HistoryFilterChoice(None, 'Усі', 'all')
        unknown = HistoryFilterChoice(None, 'Невідомий / непризначений', 'unknown')
        return HistoryScreen('Історія платежів та показників', tuple(periods), None if periods else 'Історія порожня.',
                             'Експорт повного діапазону', self.context, filters,
                             (all_choice,) + tuple(HistoryFilterChoice(a.account_id, _history_account_title(a)) for a in snapshot.accounts),
                             (all_choice, unknown) + tuple(HistoryFilterChoice(key, providers.get(key, key)) for key in sorted(available_providers - {None})),
                             (all_choice, unknown) + tuple(HistoryFilterChoice(key, types.get(key, key)) for key in sorted(available_types - {None})),
                             _account_summaries(snapshot), 'Обліковий місяць; підсумок оплат усього рахунку без розподілу за типами')

    def details(self, period):
        details = self._period_reader.get_period_details(period)
        if details is None:
            raise NotFoundError(f"Період {period} не знайдено")
        utilities = tuple(_utility_details_tab(utility) for utility in details.utilities)
        account_groups = {}
        for utility in details.utilities:
            account_groups.setdefault(
                utility.account_key or utility.service_key, [],
            ).append(utility)
        settlement_rows = []
        for account_key, account_utilities in account_groups.items():
            settlement = next(
                item for item in self._account_ledger.get(account_key).periods
                if item.period == period
            )
            settlement_rows.append(DataRow((
                " + ".join(utility.title for utility in account_utilities),
                _money_text(settlement.amount),
                _money_text(settlement.recorded_payments),
                _money_text(settlement.credit_applied),
                _balance_text(settlement.balance_as_of_period),
                _settlement_status_text(settlement),
            )))
        summary_rows = tuple(
            DataRow(_summary_row(utility)) for utility in details.utilities
        ) + (DataRow((
            "РАЗОМ", "", "", _money_text(details.calculated_total),
            _money_text(details.billed_total),
        ), role=RowRole.TOTAL),)
        return DetailsScreen(
            period=period,
            title=f"Деталі рахунків: {_period_name(period)}",
            summary=DataTable((
                "Послуга", "Показники", "Тарифні позиції", "Розраховано",
                "Нараховано",
            ), summary_rows),
            settlements=DataTable((
                "Рахунок", "Зобов’язання", "Сплачено за період",
                "Зараховано з переплати", "Баланс після періоду", "Статус",
            ), tuple(settlement_rows)),
            utilities=utilities,
            back_label="← Назад",
            context=self.context,
        )

    def quick_report(self, period):
        details = self._period_reader.get_period_details(period)
        if details is None:
            raise NotFoundError(f"Період {period} не знайдено")
        return QuickReportScreen(
            period=period,
            window_title="Звіт для месенджерів",
            title="Передача показників в один клік",
            cards=build_quick_report(details),
            copy_label="Копіювати",
            copied_label="Скопійовано! ✓",
            context=self.context,
        )

    def export_form(self):
        periods = tuple(sorted(self._period_reader.list_periods()))
        if not periods:
            raise NotFoundError("Немає записів для експорту")
        return ExportForm(
            title="Налаштування експорту",
            prompt="Виберіть діапазон періодів для експорту:",
            periods=periods,
            default_start=periods[max(0, len(periods) - 12)],
            default_end=periods[-1],
            format_text="Формат файлу: універсальний Excel v2 (.xlsx)",
            export_label="Експортувати",
            context=self.context,
        )

    def build_export(self, command):
        problems = tuple(
            FieldProblem(field, "Оберіть доступний період")
            for field, value in (
                ("export.start_period", command.start_period),
                ("export.end_period", command.end_period),
            ) if not isinstance(value, str) or not value
        )
        if problems:
            raise ValidationError("Оберіть діапазон експорту", problems)
        if command.start_period > command.end_period:
            raise ValidationError(
                "Початковий місяць не може бути пізнішим за кінцевий",
                (FieldProblem("export.start_period", "Оберіть місяць не пізніше кінцевого"),),
            )
        available = set(self._period_reader.list_periods())
        unknown = {
            period for period in (command.start_period, command.end_period)
            if period not in available
        }
        if unknown:
            raise ValidationError("Обраний період недоступний для експорту")
        periods = self._period_reader.list_period_details(
            command.start_period, command.end_period,
        )
        if not periods:
            raise NotFoundError("Не знайдено даних у вибраному діапазоні")
        settlements = []
        settlement_cache = {}
        for details in periods:
            account_groups = {}
            for utility in details.utilities:
                account_groups.setdefault(
                    utility.account_key or utility.service_key, [],
                ).append(utility)
            for account_key, utilities in account_groups.items():
                if account_key not in settlement_cache:
                    settlement_cache[account_key] = self._account_ledger.get(
                        account_key,
                    )
                account = settlement_cache[account_key]
                period_settlement = next(
                    item for item in account.periods if item.period == details.period
                )
                settlements.append(AccountPeriodSettlementView(
                    period=details.period,
                    account_key=account_key,
                    title=" + ".join(utility.title for utility in utilities),
                    account_number=utilities[0].account_number,
                    amount=period_settlement.amount,
                    recorded_payments=period_settlement.recorded_payments,
                    credit_applied=period_settlement.credit_applied,
                    balance=period_settlement.balance_as_of_period,
                    status=period_settlement.status,
                ))
        if self.context and self.context.household_id:
            present = {(s.account_key, s.period) for s in settlements}
            for account_id, account in self._account_ledger.accounts():
                for item in account.periods:
                    if command.start_period <= item.period <= command.end_period and (account_id, item.period) not in present:
                        settlements.append(AccountPeriodSettlementView(item.period, account_id, 'Історичний рахунок', '', item.amount, item.recorded_payments, item.credit_applied, item.balance_as_of_period, item.status))
        try:
            workbook = self._export_builder(
                periods, tuple(settlements), command.start_period, command.end_period,
            )
        except Exception as error:
            raise ConflictError("Не вдалося сформувати Excel-звіт") from error
        return ExportArtifact(
            workbook=workbook,
            suggested_filename=(
                f"Комуналка_експорт_{getattr(periods[0], 'household_id', '') + '_' if self.context and self.context.household_id else ''}{command.start_period}_to_"
                f"{command.end_period}.xlsx"
            ),
        )


def _period_name(period):
    try:
        year, month = map(int, period.split("-"))
        return f"{UKR_MONTHS[month]} {year}"
    except (ValueError, KeyError):
        return period


def _household_dashboard_card(utility, charge, facts, context, settlement, account_settlement, now):
    if charge.skipped:
        actions = [(ActionKey.CANCEL_SKIP, "Скасувати пропуск", ActionTone.WARNING)]
    else:
        actions = [(ActionKey.BILLED, "Нараховано", ActionTone.SECONDARY)]
        if settlement.status is SettlementStatus.OUTSTANDING:
            actions.append((ActionKey.PAY, "Сплатити", ActionTone.SUCCESS))
        source_payment = any(
            fact.kind == 'payment' and fact.reversal is None
            and fact.account_id == charge.account_id and fact.source_month == charge.month
            and fact.service_id == charge.service_id for fact in facts
        )
        if settlement.status is SettlementStatus.OUTSTANDING and not source_payment:
            actions.append((ActionKey.SKIP, "Пропустити", ActionTone.WARNING))
    if charge.skipped:
        label, tone = "Пропущено", StatusTone.PREPAID
    elif settlement.status is SettlementStatus.OUTSTANDING:
        partial = bool(settlement.payments or settlement.credit_applied)
        label, tone = ("Рахунок частково сплачено", StatusTone.WARNING) if partial else ("Рахунок не сплачено", StatusTone.UNPAID)
    else:
        label, tone = {SettlementStatus.SETTLED: ("Рахунок сплачено", StatusTone.PAID), SettlementStatus.COVERED_BY_CREDIT: ("Рахунок покрито переплатою", StatusTone.PAID), SettlementStatus.NO_OBLIGATION: ("Немає нарахування за рахунком", StatusTone.NEUTRAL)}[settlement.status]
    return DashboardCard(
        service_key=utility.key, title=utility.title, description=utility.description,
        account_number=utility.account_number, account_balance_display=(f"Переплата рахунку: {settlement.balance_as_of_period:.2f} грн" if settlement.balance_as_of_period > 0 else None),
        status_label=label, status_tone=tone,
        amounts=(_dashboard_amount("calculated", "Розраховано програмою", utility.calculated, utility.key),
                 _dashboard_amount("billed", "Нараховано компанією", utility.billed, utility.key)),
        actions=tuple(DashboardAction(key, title, tone, command=DesktopActionCommand(context, key, charge.month, charge.service_id)) for key, title, tone in actions),
        context=context, account_id=charge.account_id, provider_id=charge.provider_id,
        service_type_id=charge.service_type_id,
    )


def _dashboard_card(utility, settlement, account_settlement, now, context=None):
    statuses = {
        SettlementStatus.NO_OBLIGATION: ("Немає нарахування", StatusTone.NEUTRAL),
        SettlementStatus.SETTLED: ("Сплачено", StatusTone.PAID),
        SettlementStatus.COVERED_BY_CREDIT: ("Покрито переплатою", StatusTone.PAID),
        SettlementStatus.SKIPPED: ("Пропущено", StatusTone.PREPAID),
    }
    paid_for_period = settlement.amount > 0 and settlement.recorded_payments >= settlement.amount
    if paid_for_period:
        status_label, status_tone = "За період сплачено", StatusTone.PAID
        actions = []
        if settlement.balance_as_of_period < 0:
            actions.append(DashboardAction(ActionKey.PAY, "Погасити борг", ActionTone.SUCCESS))
        if settlement.recorded_payments > 0:
            actions.append(DashboardAction(ActionKey.CANCEL_PAYMENT, "Скасувати оплату", ActionTone.WARNING))
    elif settlement.status is SettlementStatus.OUTSTANDING:
        has_allocation = bool(settlement.payments or settlement.credit_applied)
        status_label = "Частково сплачено" if has_allocation else "Не сплачено"
        status_tone = StatusTone.WARNING if has_allocation else StatusTone.UNPAID
        actions = [
            DashboardAction(ActionKey.BILLED, "Нараховано", ActionTone.SECONDARY),
            DashboardAction(ActionKey.PAY, "Сплатити", ActionTone.SUCCESS),
        ]
        if settlement.recorded_payments > 0:
            actions.append(DashboardAction(ActionKey.CANCEL_PAYMENT, "Скасувати оплату", ActionTone.WARNING))
        if not has_allocation:
            actions.append(DashboardAction(ActionKey.SKIP, "Пропустити", ActionTone.WARNING))
    else:
        status_label, status_tone = statuses[settlement.status]
        if settlement.status is SettlementStatus.NO_OBLIGATION:
            actions = [DashboardAction(ActionKey.BILLED, "Нараховано", ActionTone.SECONDARY)]
        elif settlement.status is SettlementStatus.SKIPPED:
            actions = [DashboardAction(ActionKey.CANCEL_SKIP, "Скасувати пропуск", ActionTone.WARNING)]
        else:
            actions = []
    return DashboardCard(
        service_key=utility.key, title=utility.title, description=utility.description,
        account_number=utility.account_number,
        account_balance_display=_account_balance_display(
            settlement, account_settlement, now,
        ),
        status_label=status_label, status_tone=status_tone,
        amounts=(
            _dashboard_amount("calculated", "Розраховано програмою", utility.calculated, utility.key),
            _dashboard_amount("billed", "Нараховано компанією", utility.billed, utility.key),
        ), actions=tuple(replace(action, command=DesktopActionCommand(context, action.key, settlement.period, utility.key)) if context else action for action in actions),
        context=context,
    )


def _account_balance_display(settlement, account_settlement, now):
    balance = settlement.balance_as_of_period
    if balance > 0:
        return f"Переплата рахунку: {balance:.2f} грн"
    if balance >= 0:
        return None
    if _all_outstanding_payments_are_within_due_date(
        account_settlement, settlement.period, now.date(),
    ):
        return f"До оплати: {-balance:.2f} грн"
    return f"Борг рахунку: {-balance:.2f} грн"


def _all_outstanding_payments_are_within_due_date(
    account_settlement, through_period, today,
):
    outstanding = (
        item for item in account_settlement.periods
        if item.period <= through_period and item.status is SettlementStatus.OUTSTANDING
    )
    due_dates = tuple(payment_due_date(item.period) for item in outstanding)
    return bool(due_dates) and all(today <= due_date for due_date in due_dates)


def _dashboard_amount(key, label, value, selection_group):
    return DashboardAmount(
        key, label, value, f"{value:.2f} грн" if value is not None else "-- грн",
        value is not None, value is not None, selection_group,
    )


def _history_period(details, settlements, context=None):
    account_groups = {}
    for utility in details.utilities:
        account_groups.setdefault(utility.account_key or utility.service_key, []).append(utility)
    period_settlements = {}
    for account_key in account_groups:
        settlement = next((
            item for item in settlements[account_key].periods
            if item.period == details.period
        ), None)
        if settlement is None:
            raise RuntimeError(
                f"Missing settlement for account {account_key!r} in {details.period}"
            )
        period_settlements[account_key] = settlement
    return HistoryPeriod(
        period=details.period, title=_period_name(details.period),
        paid_total_display=(
            f"{sum((item.recorded_payments for item in period_settlements.values()), Decimal('0')):.2f} грн"
        ),
        services=tuple(
            _history_account(account_groups[account_key], period_settlements[account_key])
            for account_key in account_groups
        ),
        actions=(HistoryAction(ActionKey.DETAILS, "Детально", ActionTone.SECONDARY, command=DesktopActionCommand(context, ActionKey.DETAILS, details.period, "") if context else None),),
        context=context,
    )


def _history_account(utilities, settlement):
    title = " + ".join(utility.title for utility in utilities)
    if settlement.status is SettlementStatus.SETTLED:
        return HistoryServiceSummary(title, f"{settlement.amount:.2f} грн", StatusTone.PAID)
    if settlement.status is SettlementStatus.COVERED_BY_CREDIT:
        return HistoryServiceSummary(title, "Покрито переплатою", StatusTone.PAID)
    if settlement.status is SettlementStatus.SKIPPED:
        return HistoryServiceSummary(title, "Пропущено", StatusTone.PREPAID)
    if settlement.status is SettlementStatus.NO_OBLIGATION:
        return HistoryServiceSummary(title, "Немає нарахування", StatusTone.NEUTRAL)
    allocated = settlement.payments + settlement.credit_applied
    if allocated:
        return HistoryServiceSummary(title, f"Частково: {allocated:.2f} грн", StatusTone.WARNING)
    return HistoryServiceSummary(title, "Не сплачено", StatusTone.UNPAID)


def _summary_row(utility):
    return (utility.title, _readings_text(utility), _rates_text(utility), _money_text(utility.calculated), _money_text(utility.billed))


def _utility_details_tab(utility):
    readings = None
    if utility.readings:
        readings = DataTable(("Показник", "Поточний", "Попередній", "Різниця"), tuple(DataRow(_reading_row(reading)) for reading in utility.readings))
    calculation = None
    calculation_message = None
    if utility.calculation_details is CalculationDetailsStatus.SNAPSHOT:
        calculation = DataTable(("Складова", "Кількість / споживання", "Тариф", "Сума"), tuple(DataRow(_calculation_row(line)) for line in utility.lines))
    elif utility.calculation_details is CalculationDetailsStatus.NOT_APPLICABLE:
        calculation_message = "Сума вводиться з рахунку; програмний розрахунок не виконується."
    else:
        calculation_message = "Історична деталізація цього розрахунку не зберігалася."
    return UtilityDetailsTab(
        title=utility.title, account_text=_utility_account_text(utility), readings=readings,
        calculation=calculation, calculation_message=calculation_message,
        totals=(("Розраховано", _money_text(utility.calculated)), ("Нараховано", _money_text(utility.billed))),
    )


def _utility_account_text(utility):
    reading_account_key = getattr(utility, "reading_account_key", "")
    reading_account_number = getattr(utility, "reading_account_number", "")
    context = getattr(utility, "quick_report_context", None)
    account_key = context.account_key if context is not None else utility.account_key
    submission_account_explicit = (
        context.submission_account_explicit if context is not None
        else getattr(utility, 'submission_account_explicit', False)
    )
    if submission_account_explicit or (reading_account_key and reading_account_key != account_key):
        lines = []
        if utility.account_number:
            lines.append(f"Платіжний особовий рахунок: {utility.account_number}")
        if reading_account_number:
            lines.append("Особовий рахунок подання показників: " + reading_account_number)
        if not reading_account_number:
            lines.append('Особовий рахунок подання показників не вказаний')
        return "\n".join(lines) or None
    if utility.account_number:
        return f"Особовий рахунок: {utility.account_number}"
    return None


def _settlement_status_text(settlement):
    if settlement.status is SettlementStatus.OUTSTANDING:
        return "Частково сплачено" if settlement.payments or settlement.credit_applied else "Не сплачено"
    return {
        SettlementStatus.NO_OBLIGATION: "Немає нарахування",
        SettlementStatus.SETTLED: "Сплачено",
        SettlementStatus.COVERED_BY_CREDIT: "Покрито переплатою",
        SettlementStatus.SKIPPED: "Пропущено",
    }[settlement.status]


def _reading_row(reading):
    unit = f" {reading.unit}" if reading.unit else ""
    current = f"{_decimal_text(reading.value)}{unit}"
    if reading.previous is None:
        previous = difference = "—"
    else:
        previous = f"{_decimal_text(reading.previous)}{unit}"
        difference = f"{_decimal_text(reading.value - reading.previous)}{unit}"
    return reading.title, current, previous, difference


def _calculation_row(line):
    quantity = (
        f"{line.quantity:.2f}"
        if line.interval_start is not None and line.quantity is not None
        else _decimal_text(line.quantity)
    )
    if line.quantity is not None and line.unit:
        quantity += f" {line.unit}"
    rate = f"{_decimal_text(line.rate)} грн"
    if line.unit:
        rate += f"/{line.unit}"
    title = line.title
    if line.interval_start is not None:
        title += f" ({line.interval_start} — {line.interval_end})"
    return title, quantity, rate, _money_text(line.amount)


def _readings_text(utility):
    if not utility.readings:
        return "—"
    return "\n".join(
        f"{reading.title}: {_decimal_text(reading.value)} {reading.unit}".rstrip()
        for reading in utility.readings
    )


def _rates_text(utility):
    if utility.calculation_details is CalculationDetailsStatus.NOT_APPLICABLE:
        return "За рахунком"
    if utility.calculation_details is CalculationDetailsStatus.UNAVAILABLE_LEGACY:
        return "Історична деталізація недоступна"
    return "\n".join(
        f"{line.title}: {_decimal_text(line.rate)}" + (f" грн/{line.unit}" if line.unit else " грн")
        for line in utility.lines
    )


def _money_text(value):
    return "—" if value is None else f"{value:.2f} грн"


def _balance_text(value):
    if value < 0:
        return f"Борг: {-value:.2f} грн"
    if value > 0:
        return f"Переплата: {value:.2f} грн"
    return "0.00 грн"


def _decimal_text(value):
    return "—" if value is None else format(value.normalize(), "f")


def _history_account_title(account):
    return ' · '.join(filter(None, (account.provider_name, account.account_number, account.title,
                                   ', '.join(dict.fromkeys(title for _, title in account.agreements))))) or 'Рахунок без назви'


def _account_summaries(snapshot):
    return tuple(DashboardAccountSummary(a.account_id, _history_account_title(a),
                                        _balance_text(a.settlement.balance),
                                        'Баланс усього рахунку') for a in snapshot.accounts)


def _history_month_matches(month, filters):
    return (filters.start_month is None or month >= filters.start_month) and (filters.end_month is None or month <= filters.end_month)


def _validate_history_dates(filters):
    for field in ('start_month', 'end_month'):
        value = getattr(filters, field)
        if value is not None:
            try:
                validate_month(value)
            except (HouseholdError, TypeError, ValueError) as error:
                raise ValidationError('Некоректний обліковий місяць', (FieldProblem('history.' + field, 'Введіть YYYY-MM'),)) from error
    if filters.start_month and filters.end_month and filters.start_month > filters.end_month:
        raise ValidationError('Початок пізніше кінця', (FieldProblem('history.start_month', 'Виправте діапазон'),))
    for field, unknown in (('provider_id', filters.unknown_provider), ('service_type_id', filters.unknown_type)):
        if unknown and getattr(filters, field) is not None:
            raise ValidationError('Суперечливий фільтр', (FieldProblem('history.' + field, 'Оберіть одне значення'),))
