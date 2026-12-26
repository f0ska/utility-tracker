"""The getting-started guide: what the selected household still needs and where to add it."""
from collections.abc import Callable
from dataclasses import dataclass

from application.desktop.contract import GettingStartedProgress
from core.households import HouseholdContext
from presentation.views import Page

TITLE = 'Початок роботи'


@dataclass(frozen=True)
class GuideState:
    """What the guide shows, bound to the workspace it was read from."""

    context: HouseholdContext | None
    progress: GettingStartedProgress | None
    has_active_households: bool


@dataclass(frozen=True)
class _Step:
    target: str
    title: str
    description: str
    command: str
    done: bool
    required: bool = True

    @property
    def status(self) -> str:
        if self.done:
            return '✓ Виконано' if self.required else '✓ Виконано · за потреби'
        return 'Ще не виконано' if self.required else 'За потреби'


def _steps(progress: GettingStartedProgress) -> tuple[_Step, ...]:
    return (
        _Step('household', 'Створіть оселю', 'У кожній оселі окремі послуги, лічильники й нарахування.',
              'Керування оселями', True),
        _Step('providers', 'Додайте постачальників',
              'Першого постачальника можна додати під час створення послуги в каталозі.',
              'Постачальники' if progress.providers else 'Додати через каталог', progress.providers),
        _Step('catalogue', 'Налаштуйте послуги',
              'Додайте послуги до спільного каталогу та вкажіть їхніх постачальників.',
              'Послуги каталогу', progress.catalogue_services),
        _Step('tariffs', 'Додайте тарифи',
              'Тариф потрібен для фіксованого нарахування або розрахунку за показниками.',
              'Тарифи', progress.tariffs, progress.tariffs_required),
        _Step('meters', 'Встановіть лічильники',
              'Для розрахунку за показниками потрібен сумісний лічильник у цій оселі.',
              'Лічильники', progress.meters, progress.meters_required),
        _Step('services', 'Підключіть послуги оселі',
              'Створіть особовий рахунок постачальника та прив’язаний до нього платіжний рахунок. '
              'Для щомісячної суми від постачальника тариф і лічильник не потрібні.',
              'Послуги оселі', progress.connections),
        _Step('period', 'Внесіть перші нарахування',
              'Відкрийте форму періоду й збережіть нарахування за послугу.',
              'Відкрити форму періоду', progress.charges),
    )


def render_guide(page: Page, guide: GuideState, navigate: Callable[[str], None]) -> None:
    """Show the guide on a page; navigate receives the target of a step."""
    page.start(TITLE)
    if guide.progress is None:
        if guide.has_active_households:
            page.add_text('Оберіть оселю, щоб побачити її прогрес.')
        else:
            page.add_text('Створіть першу оселю, щоб налаштувати послуги й вести нарахування.')
            page.add_body_command('household', 'Створити оселю', lambda: navigate('household'), role='primary')
        return
    steps = _steps(guide.progress)
    completed = sum(step.done for step in steps if step.required)
    total = sum(step.required for step in steps)
    page.add_progress(completed, total, f'Виконано {completed} з {total}')
    for step in steps:
        page.add_step(
            step.target, step.title, step.description, status=step.status, done=step.done,
            caption=step.command, callback=lambda target=step.target: navigate(target),
        )
