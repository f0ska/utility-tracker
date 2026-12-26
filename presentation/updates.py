"""Ukrainian text for the version of the program and its updates."""

from application.updates import RELEASE_PAGE, Build, UpdateFailure, Version

DOWNLOAD_CAPTION = "Завантажити"
CHECKING_MESSAGE = "Перевіряється наявність нової версії…"
UP_TO_DATE_MESSAGE = "У вас найновіша версія."
BROWSER_FAILURE_MESSAGE = f"Не вдалося відкрити браузер. Нова версія є на сторінці {RELEASE_PAGE}"

_FAILURES = {
    UpdateFailure.NETWORK: "Немає зв'язку з GitHub. Перевірте підключення до інтернету.",
    UpdateFailure.SERVICE_BUSY: "GitHub тимчасово не відповідає. Повторіть спробу пізніше.",
    UpdateFailure.UNEXPECTED: "GitHub надіслав неочікувану відповідь.",
}


def build_message(build: Build) -> str:
    if not build.packaged:
        return "Програму запущено з вихідного коду. Вона не оновлюється сама."
    if build.version is None:
        return "Це тестова збірка без номера версії. Вона не перевіряє наявність нових версій."
    return f"Встановлена версія: {build.version}."


def offer_message(version: Version) -> str:
    return f"Доступна версія {version}."


def check_failure_message(reason: UpdateFailure) -> str:
    return f"Не вдалося перевірити наявність нової версії. {_FAILURES[reason]}"
