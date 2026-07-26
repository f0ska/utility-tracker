from application.desktop_contract import (
    DataRow,
    DataTable,
    DetailsScreen,
    RowRole,
    UtilityDetailsTab,
)


class RecordingDetailsCallbacks:
    def __init__(self):
        self.calls: list[tuple[str]] = []

    def close_details(self) -> None:
        self.calls.append(("close",))


def maximal_details_screen(
    title: str = "Деталі за Червень & <2026>",
) -> DetailsScreen:
    summary = DataTable(
        ("Послуга", "Сума"),
        (
            DataRow(("Газ", "100.00 грн")),
            DataRow(("Разом", "100.00 грн"), RowRole.TOTAL),
        ),
    )
    settlements = DataTable(
        ("Рахунок", "Сплачено", "Баланс"),
        (DataRow(("Газ", "80.00 грн", "-20.00 грн")),),
    )
    readings = DataTable(
        ("Канал", "Поточний", "Спожито"),
        (DataRow(("День", "10450", "10")),),
    )
    calculation = DataTable(
        ("Складова", "Тариф", "Сума"),
        (DataRow(("Енергія", "4.32", "43.20 грн")),),
    )
    return DetailsScreen(
        period="2026-06",
        title=title,
        summary=summary,
        settlements=settlements,
        utilities=(
            UtilityDetailsTab(
                title="Електрика",
                account_text="Особовий рахунок: ELEC-1",
                readings=readings,
                calculation=calculation,
                calculation_message=None,
                totals=(
                    ("Розраховано", "43.20 грн"),
                    ("Сплачено", "40.00 грн"),
                ),
            ),
            UtilityDetailsTab(
                title="Сміття",
                account_text=None,
                readings=None,
                calculation=None,
                calculation_message="Нараховується компанією",
                totals=(("Нараховано", "50.00 грн"),),
            ),
        ),
        back_label="Назад",
    )
