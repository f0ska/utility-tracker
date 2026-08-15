from dataclasses import dataclass
from decimal import Decimal

from core.period_workflow import PeriodCalculationError
from core.tariff_dates import normalize_effective_date


@dataclass(frozen=True)
class RateUpdate:
    service_key: str
    component_key: str
    effective_from: str
    value: Decimal | None

    def validate(self) -> None:
        try:
            normalize_effective_date(self.effective_from)
        except ValueError as error:
            raise PeriodCalculationError(str(error)) from error
        if self.value is not None and (
            not self.value.is_finite() or self.value < 0
        ):
            raise PeriodCalculationError(
                "Tariff rate must be finite and non-negative"
            )
