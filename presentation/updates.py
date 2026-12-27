"""Ukrainian text for the version of the program and its updates."""

from enum import Enum

from application.updates import (
    RELEASE_PAGE,
    Build,
    InstallStage,
    UpdateFailure,
    UpdateStatus,
)

CHECKING_MESSAGE = "Перевіряється наявність нової версії…"
UP_TO_DATE_MESSAGE = "У вас найновіша версія."
BROWSER_FAILURE_MESSAGE = f"Не вдалося відкрити браузер. Нова версія є на сторінці {RELEASE_PAGE}"


class UpdateCommand(Enum):
    """What the strip and the settings offer for a newer version; the value is the caption."""

    INSTALL = "Встановити"
    RETRY = "Повторити"
    RESTART = "Перезапустити"
    RELEASE_PAGE = "Завантажити"


_FAILURES = {
    UpdateFailure.NETWORK: "Немає зв'язку з GitHub. Перевірте підключення до інтернету.",
    UpdateFailure.SERVICE_BUSY: "GitHub тимчасово не відповідає. Повторіть спробу пізніше.",
    UpdateFailure.UNEXPECTED: "GitHub надіслав неочікувану відповідь.",
    UpdateFailure.WITHDRAWN: "Цього випуску більше немає на GitHub.",
    UpdateFailure.DAMAGED: "Завантажений файл не збігається з опублікованим.",
    UpdateFailure.STORAGE: "Не вдалося записати файл. Перевірте, чи є вільне місце на диску.",
    UpdateFailure.OTHER_WINDOWS: "Закрийте інші вікна UtilityTracker і повторіть спробу.",
    UpdateFailure.BACKUPS_BUSY: "Зачекайте на завершення операції з резервними копіями і повторіть спробу.",
    UpdateFailure.COPY_FAILED: "Не вдалося створити копію бази даних. Подробиці записано в журналі.",
    UpdateFailure.NOT_REPLACEABLE: "Файл програми не можна замінити: змінилися його розташування або права доступу.",
    UpdateFailure.NOT_REPLACED: "Не вдалося замінити файл програми.",
}


def build_message(build: Build) -> str:
    if not build.packaged:
        return "Програму запущено з вихідного коду. Вона не оновлюється сама."
    if build.version is None:
        return "Це тестова збірка без номера версії. Вона не перевіряє наявність нових версій."
    return f"Встановлена версія: {build.version}."


def check_failure_message(reason: UpdateFailure) -> str:
    return f"Не вдалося перевірити наявність нової версії. {_FAILURES[reason]}"


def update_message(status: UpdateStatus) -> str:
    """Say how far the update is; empty when there is none."""
    if status.stage is InstallStage.DOWNLOADING:
        return f"Завантажується версія {status.installing}: {status.progress} %"
    if status.stage is InstallStage.PREPARED:
        return (
            f"Версія {status.installing} готова до встановлення. Перезапустіть програму; "
            "незбережені зміни буде втрачено."
        )
    if status.stage is InstallStage.COPYING:
        return "Створюється копія бази даних. Після цього програма перезапуститься з новою версією."
    return "" if status.offer is None else f"Доступна версія {status.offer}."


def repair_message(status: UpdateStatus) -> str:
    """Say what to do when the installed program is lost in the update; empty for the other packages."""
    if not status.build.installed or status.stage not in (InstallStage.PREPARED, InstallStage.COPYING):
        return ""
    return (
        f"Якщо після оновлення програма не відкриється, завантажте інсталятор зі сторінки {RELEASE_PAGE} "
        "і запустіть його ще раз. Ваші дані збережуться."
    )


def update_failure_message(status: UpdateStatus) -> str:
    """Say why the last command of the installation failed; empty when it did not."""
    if status.install_failure is None:
        return ""
    reason = _FAILURES[status.install_failure]
    if status.stage is not None:
        return reason
    return f"Не вдалося підготувати версію {status.installing}. {reason}"


def update_commands(status: UpdateStatus) -> tuple[UpdateCommand, ...]:
    if status.stage is InstallStage.DOWNLOADING:
        return ()
    if status.stage is not None:
        # It stays in its place while the window takes no input.
        return (UpdateCommand.RESTART,)
    if status.offer is None:
        return ()
    if not status.installable:
        return (UpdateCommand.RELEASE_PAGE,)
    if status.install_failure is not None:
        # The offer can have changed since the failed command.
        repeated = status.offer == status.installing
        return (UpdateCommand.RETRY if repeated else UpdateCommand.INSTALL, UpdateCommand.RELEASE_PAGE)
    return (UpdateCommand.INSTALL,)


def update_strip_message(status: UpdateStatus) -> str:
    failure = update_failure_message(status)
    if failure and status.stage is None and status.offer == status.installing:
        return failure
    return " ".join(filter(None, (failure, update_message(status))))


def update_not_applied_message(reason: UpdateFailure) -> str:
    """Explain, after the window has closed, why the program did not restart into the new version."""
    if reason is UpdateFailure.NOT_STARTED:
        return "Нову версію встановлено, але не вдалося запустити. Запустіть програму самостійно."
    return (
        f"Нову версію не встановлено. {_FAILURES[reason]}\n"
        "Попередня версія залишилася на місці. Запустіть її знову: вона ще раз запропонує оновлення."
    )
