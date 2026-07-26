from application.desktop_contract import ExportForm, QuickReportScreen
from presentation.quick_report import QuickReportCard, QuickReportItem


def quick_report_screen() -> QuickReportScreen:
    return QuickReportScreen(
        period="2026-06",
        window_title="Швидкий звіт",
        title="Показники за Червень 2026",
        cards=(
            QuickReportCard(
                "Електрика",
                (
                    QuickReportItem(
                        "Реквізити + показники:",
                        "10000000000001 4210 10450",
                    ),
                ),
            ),
            QuickReportCard(
                "Газ & вода <без markup>",
                (
                    QuickReportItem("Особовий рахунок:", "1000000002"),
                    QuickReportItem("", "1836"),
                ),
            ),
        ),
        copy_label="Копіювати",
        copied_label="Скопійовано",
    )


def export_form(**overrides: object) -> ExportForm:
    values: dict[str, object] = {
        "title": "Експорт",
        "prompt": "Оберіть період:",
        "periods": ("2026-04", "2026-05", "2026-06"),
        "default_start": "2026-04",
        "default_end": "2026-06",
        "format_text": "Формат: Excel (.xlsx)",
        "export_label": "Експортувати",
    }
    values.update(overrides)
    return ExportForm(**values)  # type: ignore[arg-type]
