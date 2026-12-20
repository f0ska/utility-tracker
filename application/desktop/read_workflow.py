from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

from application.desktop.contract import (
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
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
    NotFoundError,
    QuickReportCard,
    QuickReportScreen,
    ReminderTone,
    RowRole,
    StatusTone,
    UtilityDetailsTab,
    ValidationError,
)
from application.household_storage import HouseholdPeriodDetails
from constants import UKR_MONTHS
from core.households import HouseholdContext
from core.period_workflow import CalculationDetailsStatus
from core.reminders import Reminder, ReminderKind
from core.settlement import AccountPeriodSettlementView, SettlementStatus


class DesktopReadWorkflow:
    """Read-side projections and exports for the desktop application."""

    def __init__(
        self, period_reader, account_ledger, export_builder, clock, context: HouseholdContext,
        *, quick_report_builder: Callable[[HouseholdPeriodDetails], tuple[QuickReportCard, ...]],
    ):
        self._period_reader = period_reader
        self._account_ledger = account_ledger
        self._export_builder = export_builder
        self._quick_report_builder = quick_report_builder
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
        snapshot = self._account_ledger.history_snapshot()
        classified = {(charge.month, charge.service_id): charge for charge in snapshot.charges}
        account_settlements = {account.account_id: account.settlement for account in snapshot.accounts}
        cards = []
        grouped = {}
        for utility in utilities:
            charge = classified[period, utility.key]
            settlement = account_settlements[charge.account_id]
            month_settlement = next(item for item in settlement.periods if item.period == period)
            card = _household_dashboard_card(utility, charge, snapshot.facts, self.context, month_settlement)
            cards.append(card)
            grouped.setdefault(charge.service_type_id, []).append(card)
        titles = dict(snapshot.service_types)
        groups = tuple(
            DashboardGroup(key, titles.get(key, 'Невідомий тип послуги'),
                           tuple(sorted(cards, key=lambda card: (card.provider_id or '', card.account_id or ''))))
            for key, cards in grouped.items()
        )
        return DashboardScreen(
            period=period,
            title=f"Поточний стан на {_period_name(period)}",
            reminders=reminders,
            cards=tuple(cards),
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
            groups=groups,
            accounts=_account_summaries(snapshot),
            has_saved_charge=bool(snapshot.charges),
        )

    def history(self, filters=None):
        snapshot = self._account_ledger.history_snapshot()
        accounts = {a.account_id: a for a in snapshot.accounts}
        types = dict(snapshot.service_types)
        charges = snapshot.charges
        source_charges = {(c.month, c.service_id): c for c in snapshot.charges}
        facts = []
        for fact in snapshot.facts:
            source = source_charges.get((fact.source_month, fact.service_id))
            membership = {c.service_type_id for c in snapshot.charges if c.account_id == fact.account_id and c.month == fact.effective_month} or {None}
            type_ids = {source.service_type_id} if source else membership
            explanation = ('Оплата конкретного збереженого нарахування' if source else
                           'Факт усього рахунку; без розподілу за послугами: ' + ', '.join(sorted(types.get(t, 'Невідомий / непризначений тип') for t in type_ids)))
            title = _history_account_title(accounts[fact.account_id])
            facts.append(HistoryFactRow(fact, title, 'Оплата' if fact.kind == 'payment' else 'Коригування',
                                       _money_text(fact.amount), explanation, 'Сторновано' if fact.reversal else 'Дійсний', fact.reversal is None))
            if fact.reversal:
                facts.append(HistoryFactRow(fact, title, 'Сторнування', _money_text(-fact.amount), explanation,
                                           fact.reversal.reason, False, True))
        saved = {d.period: d for d in self._period_reader.list_period_details()}
        saved_months = set(saved)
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
            eligible = tuple(
                charge for charge in month_charges
                if _charge_can_pay(charge, next(
                    item for item in accounts[charge.account_id].settlement.periods if item.period == month
                ))
            )
            labels = tuple(
                ' · '.join(filter(None, (charge.title, accounts[charge.account_id].title, charge.payment_account_text)))
                for charge in eligible
            )
            label_counts = Counter(labels)
            seen: Counter[str] = Counter()
            payment_targets = []
            for charge, label in zip(eligible, labels, strict=True):
                seen[label] += 1
                suffix = f' №{seen[label]}' if label_counts[label] > 1 else ''
                payment_targets.append(HistoryAction(
                    ActionKey.PAY, f"Сплатити · {label}{suffix}", ActionTone.SUCCESS,
                    command=DesktopActionCommand(self.context, ActionKey.PAY, month, charge.service_id),
                ))
            periods.append(HistoryPeriod(month, _period_name(month), _money_text(paid), services,
                                         base.actions if base else (), self.context, month_charges, month_facts,
                                         'Деталі містять повний збережений період' if base else 'Немає збереженого періоду; доступні лише фінансові факти',
                                         tuple(payment_targets)))
        return HistoryScreen('Історія платежів та показників', tuple(periods), None if periods else 'Історія порожня.',
                             'Експорт', self.context, HistoryFilter(),
                             accounts=_account_summaries(snapshot))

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
            cards=self._quick_report_builder(details),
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
                f"Комуналка_експорт_{self.context.household_id}_{command.start_period}_to_"
                f"{command.end_period}.xlsx"
            ),
        )


def _period_name(period):
    try:
        year, month = map(int, period.split("-"))
        return f"{UKR_MONTHS[month]} {year}"
    except (ValueError, KeyError):
        return period


def _charge_can_pay(charge, settlement):
    return not charge.skipped and settlement.status is SettlementStatus.OUTSTANDING


def _household_dashboard_card(utility, charge, facts, context, settlement):
    if charge.skipped:
        actions = [(ActionKey.CANCEL_SKIP, "Скасувати пропуск", ActionTone.WARNING)]
    else:
        actions = [(ActionKey.BILLED, "Нараховано", ActionTone.SECONDARY)]
        if _charge_can_pay(charge, settlement):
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
        return HistoryServiceSummary(title, "Покрито переплатою", StatusTone.PAID, covered_by_credit=True)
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
