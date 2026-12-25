"""
Shared constants for the UtilityTracker application.

Shared presentation constants.
"""

# Logger whose warnings the main window of both desktops reports.
APP_LOGGER_NAME = "utilitytracker"

# Ukrainian month names keyed by month number (1-12).
# Used for display purposes throughout the app.
UKR_MONTHS = {
    1: "Січень", 2: "Лютий", 3: "Березень", 4: "Квітень",
    5: "Травень", 6: "Червень", 7: "Липень", 8: "Серпень",
    9: "Вересень", 10: "Жовтень", 11: "Листопад", 12: "Грудень"
}

# Payment status codes stored in the database.
STATUS_UNPAID   = 0
STATUS_PAID     = 1
STATUS_PREPAID  = 2

STATUS_LABELS = {
    STATUS_UNPAID:  "Не сплачено",
    STATUS_PAID:    "Сплачено",
    STATUS_PREPAID: "Аванс / Пропуск",
}
