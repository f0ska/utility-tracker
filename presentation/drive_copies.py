"""Ukrainian text for the Google Drive connection and the list of database copies."""

from application.drive_copies import (
    CopyRow,
    DriveActivity,
    DriveConnection,
    DriveFailure,
    DriveProblem,
    DriveView,
)
from constants import UKR_MONTHS

GOOGLE_CONNECTIONS_URL = "https://myaccount.google.com/connections"

_FAILURES = {
    DriveFailure.CLIENT_UNAVAILABLE:
        "Google Диск недоступний: немає файлу налаштувань google-client.json або його не вдалося прочитати.",
    DriveFailure.STATE_UNAVAILABLE:
        "Не вдалося прочитати або зберегти стан підключення до Google Диска.",
    DriveFailure.PASSWORD_STORE_UNAVAILABLE:
        "Системне сховище паролів недоступне або заблоковане. Розблокуйте його і повторіть спробу.",
    DriveFailure.BROWSER_UNAVAILABLE: "Не вдалося відкрити браузер.",
    DriveFailure.ACCESS_DENIED: "Доступ до Google Диска не надано.",
    DriveFailure.SCOPE_MISSING:
        "Програма не отримала дозволу на свої файли на Google Диску. "
        "Підключіться ще раз і позначте цей дозвіл у браузері.",
    DriveFailure.TIMED_OUT: "Час очікування відповіді з браузера минув. Повторіть підключення.",
    DriveFailure.CANCELLED: "Операцію скасовано.",
    DriveFailure.ACCESS_LOST: "Доступ до Google Диска втрачено. Підключіть його знову.",
    DriveFailure.DRIVE_FULL: "На Google Диску немає вільного місця. Звільніть місце і повторіть спробу.",
    DriveFailure.NETWORK: "Немає зв'язку з Google. Перевірте підключення до інтернету.",
    DriveFailure.GOOGLE_BUSY: "Google тимчасово не відповідає. Повторіть спробу пізніше.",
    DriveFailure.REJECTED: "Google відхилив запит.",
    DriveFailure.COPY_CHANGED:
        "Копію на Google Диску змінено або видалено. Виберіть копію з оновленого списку.",
    DriveFailure.BACKUPS_UNAVAILABLE:
        "Не вдалося прочитати локальну базу або список її копій. Повторіть спробу.",
    DriveFailure.UNEXPECTED: "Під час роботи з Google Диском сталася неочікувана помилка.",
}

_CONNECTIONS = {
    DriveConnection.NOT_CONNECTED: "Google Диск не підключено.",
    DriveConnection.CONNECTED: "Google Диск підключено.",
    DriveConnection.CONNECT_AGAIN: _FAILURES[DriveFailure.ACCESS_LOST],
}


_ACTIVITIES = {
    DriveActivity.CONNECTING: "Очікується дозвіл у браузері…",
    DriveActivity.DISCONNECTING: "Google Диск відключається…",
    DriveActivity.COPYING: "Виконується копіювання на Google Диск…",
    DriveActivity.LISTING: "Завантажується список копій з Google Диска…",
    DriveActivity.DOWNLOADING: "Завантажується копія з Google Диска…",
}

_FAILED_ACTIVITIES = {
    DriveActivity.CONNECTING: "Google Диск не підключено.",
    DriveActivity.DISCONNECTING: "Google Диск не відключено.",
    DriveActivity.COPYING: "Копіювання на Google Диск не виконано.",
    DriveActivity.LISTING: "Не вдалося отримати список копій з Google Диска.",
    DriveActivity.DOWNLOADING: "Не вдалося завантажити копію з Google Диска.",
}


def drive_failure_message(reason: DriveFailure) -> str:
    return _FAILURES[reason]


def drive_status_message(view: DriveView) -> str:
    if view.unavailable is not None:
        return _FAILURES[view.unavailable]
    return _CONNECTIONS[view.connection]


def drive_last_success_message(view: DriveView) -> str:
    if view.last_success is None:
        return "Копіювання на Google Диск ще не виконувалося."
    return f"Останнє копіювання: {view.last_success:%d.%m.%Y %H:%M}."


def drive_last_failure_message(view: DriveView) -> str:
    """Describe the last failed copy, or return an empty string."""
    failure = view.last_failure
    if failure is None:
        return ""
    return f"Помилка копіювання {failure.time:%d.%m.%Y %H:%M}. {_FAILURES[failure.reason]}"


def drive_disconnected_message(revoked: bool) -> str:
    if revoked:
        return "Google Диск відключено. Уже створені копії залишилися на Диску."
    return (
        "Google Диск відключено на цьому комп'ютері, але дозвіл міг залишитися у вашому "
        f"Google-акаунті. Відкличте його на сторінці {GOOGLE_CONNECTIONS_URL}"
    )


def drive_activity_message(activity: DriveActivity) -> str:
    return _ACTIVITIES[activity]


def drive_problem_message(problem: DriveProblem) -> str:
    return f"{_FAILED_ACTIVITIES[problem.activity]} {_FAILURES[problem.reason]}"


def copy_month(row: CopyRow) -> str:
    return f"{UKR_MONTHS[row.date.month]} {row.date.year}"


def copy_marks(row: CopyRow) -> tuple[str, ...]:
    """Name the places that hold the copy and mark one of another workspace."""
    return tuple(text for text, applies in (
        ("На комп'ютері", row.local is not None),
        ("На Диску", row.remote is not None),
        ("Інша інсталяція", row.other_workspace),
    ) if applies)
