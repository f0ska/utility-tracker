from dataclasses import dataclass
from enum import Enum


class ReminderKind(Enum):
    READINGS_MISSING = "readings_missing"
    PAYMENT_DUE = "payment_due"


@dataclass(frozen=True)
class Reminder:
    kind: ReminderKind
    title: str
    message: str
