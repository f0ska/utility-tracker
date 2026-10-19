from decimal import Decimal

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from core.settlement import SettlementStatus

STATUS_TEXT = {
    SettlementStatus.NO_OBLIGATION: "Немає нарахування",
    SettlementStatus.OUTSTANDING: "Не сплачено",
    SettlementStatus.SETTLED: "Сплачено",
    SettlementStatus.COVERED_BY_CREDIT: "Покрито переплатою",
    SettlementStatus.SKIPPED: "Пропущено",
}


def build_periods_workbook(periods, settlements, start_period, end_period):
    """Build a generic workbook from immutable normalized period projections."""
    periods = tuple(sorted(periods, key=lambda item: item.period))
    if not periods:
        raise ValueError("No periods to export")

    workbook = openpyxl.Workbook()
    summary = workbook.active
    assert summary is not None
    summary.title = "Періоди"
    _title(summary, "Зведена таблиця комунальних послуг", start_period, end_period)
    _table(summary, 4, ["Період", "Розраховано", "Нараховано"], [
        [item.period, item.calculated_total, item.billed_total]
        for item in periods
    ], money_columns={2, 3})

    services = workbook.create_sheet("Нарахування")
    _title(services, "Нарахування за послугами", start_period, end_period)
    _table(services, 4, [
        "Період", "Ключ послуги", "Послуга", "Особовий рахунок", "Тип",
        "Розраховано", "Нараховано", "Деталізація",
    ], [
        [period.period, utility.service_key, utility.title, utility.account_number,
         utility.billing_mode.value, utility.calculated, utility.billed,
         utility.calculation_details.value]
        for period in periods for utility in period.utilities
    ], money_columns={6, 7})

    settlement_sheet = workbook.create_sheet("Розрахунки")
    _title(
        settlement_sheet, "Взаєморозрахунки за особовими рахунками",
        start_period, end_period,
    )
    _table(settlement_sheet, 4, [
        "Період", "Ключ рахунку", "Послуги", "Особовий рахунок",
        "Зобов’язання", "Сплачено за період", "Зараховано з переплати",
        "Борг", "Переплата", "Статус",
    ], [
        [item.period, item.account_key, item.title, item.account_number,
         item.amount, item.recorded_payments, item.credit_applied,
         -item.balance if item.balance < 0 else Decimal("0"),
         item.balance if item.balance > 0 else Decimal("0"),
         STATUS_TEXT[item.status]]
        for item in settlements
    ], money_columns={5, 6, 7, 8, 9})

    readings = workbook.create_sheet("Показники")
    _title(readings, "Показники лічильників", start_period, end_period)
    _table(readings, 4, [
        "Період", "Ключ послуги", "Послуга", "Ключ каналу", "Канал",
        "Поточний", "Попередній", "Спожито", "Одиниця",
    ], [
        [period.period, utility.service_key, utility.title, reading.channel_key,
         reading.title, reading.value, reading.previous,
         _difference(reading.value, reading.previous), reading.unit]
        for period in periods for utility in period.utilities
        for reading in utility.readings
    ], decimal_columns={6, 7, 8})

    lines = workbook.create_sheet("Рядки нарахувань")
    _title(lines, "Збережені складові розрахунку", start_period, end_period)
    _table(lines, 4, [
        "Період", "Ключ послуги", "Послуга", "Ключ складової", "Складова",
        "Тип", "Початок інтервалу", "Кінець інтервалу", "Кількість", "Одиниця", "Тариф", "Сума",
    ], [
        [period.period, utility.service_key, utility.title, line.component_key,
         line.title, line.kind.value, line.interval_start, line.interval_end,
         line.quantity, line.unit, line.rate, line.amount]
        for period in periods for utility in period.utilities
        for line in utility.lines
    ], decimal_columns={9, 11}, money_columns={12})

    about = workbook.create_sheet("Про експорт")
    household_id = getattr(periods[0], 'household_id', None)
    if household_id and any(getattr(p, 'household_id', None) != household_id for p in periods):
        raise ValueError('Mixed household export')
    about.append(["Формат експорту", "5" if household_id else "4"])
    about.append(["Період від", start_period])
    about.append(["Період до", end_period])
    if household_id:
        about.append(['Оселя ID', household_id])
        about.append(['Оселя', _excel_value(periods[0].household_name)])
        about.append(['Примітка', 'Назви, особові рахунки та тарифні плани нарахувань збережені історично.'])
        identities = workbook.create_sheet('Ідентичності')
        identities.append(['Період', 'Оселя ID', 'Послуга ID', 'Тип послуги', 'Рахунок ID', 'План ID', 'Рахунок подання показників'])
        for period in periods:
            for utility in period.utilities:
                identities.append([_excel_value(v) for v in (period.period, household_id, utility.service_key, utility.preset_key, utility.account_key, utility.plan_id, utility.reading_account_number)])
    else:
        about.append(["Примітка", "Назви послуг та особові рахунки є поточними даними каталогу."])
    about.append(["Примітка", "Рядки нарахувань є збереженими історичними snapshots."])
    return workbook


def _difference(current, previous):
    return current - previous if previous is not None else None


def _title(sheet, text, start_period, end_period):
    sheet.append([text])
    sheet.cell(1, 1).font = Font(name="Segoe UI", size=14, bold=True, color="1F4E79")
    sheet.append([f"Діапазон періодів: {start_period} — {end_period}"])
    sheet.append([])


def _table(sheet, header_row, headers, rows, decimal_columns=(), money_columns=()):
    decimal_columns = set(decimal_columns)
    money_columns = set(money_columns)
    header_font = Font(name="Segoe UI", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1F4E79")
    stripe_fill = PatternFill("solid", fgColor="F2F5F8")
    side = Side(style="thin", color="D9D9D9")
    border = Border(left=side, right=side, top=side, bottom=side)

    sheet.append(headers)
    for cell in sheet[header_row]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    for row_index, values in enumerate(rows, start=header_row + 1):
        sheet.append([_excel_value(value) for value in values])
        for column_index, cell in enumerate(sheet[row_index], start=1):
            cell.border = border
            cell.alignment = Alignment(
                horizontal="right" if column_index in decimal_columns | money_columns else "left",
                vertical="center",
            )
            if row_index % 2 == 0:
                cell.fill = stripe_fill
            if column_index in money_columns:
                cell.number_format = '#,##0.00" грн"'
            elif column_index in decimal_columns:
                cell.number_format = "#,##0.########"

    for column in sheet.columns:
        max_length = max(len(str(cell.value or "")) for cell in column)
        sheet.column_dimensions[column[0].column_letter].width = min(
            max(max_length + 3, 12), 45
        )
    sheet.freeze_panes = f"A{header_row + 1}"
    sheet.auto_filter.ref = f"A{header_row}:{sheet.cell(header_row, len(headers)).coordinate}"


def _excel_value(value):
    if isinstance(value, Decimal):
        normalized = value.normalize()
        if len(normalized.as_tuple().digits) <= 15:
            return float(value)
        return _canonical_decimal(value)
    if isinstance(value, str):
        significant = value.lstrip()
        if significant.startswith(("=", "+", "-", "@")):
            return f"'{value}"
    return value


def _canonical_decimal(value):
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text
