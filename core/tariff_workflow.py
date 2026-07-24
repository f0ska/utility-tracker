from dataclasses import dataclass
from decimal import Decimal

from core.period_workflow import PeriodCalculationError, validate_period


@dataclass(frozen=True)
class RateUpdate:
    service_key: str
    component_key: str
    effective_from: str
    value: Decimal | None

    def validate(self) -> None:
        validate_period(self.effective_from)
        if self.value is not None and (
            not self.value.is_finite() or self.value < 0
        ):
            raise PeriodCalculationError(
                "Tariff rate must be finite and non-negative"
            )
