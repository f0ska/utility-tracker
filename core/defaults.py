from dataclasses import dataclass
from decimal import Decimal

from core.period_workflow import PeriodCalculationError


@dataclass(frozen=True)
class QuantityDefaultUpdate:
    service_key: str
    component_key: str
    value: Decimal

    def validate(self):
        if not self.value.is_finite() or self.value < 0:
            raise PeriodCalculationError(
                "Default quantity must be finite and non-negative"
            )
