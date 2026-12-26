"""Forms of a provider tariff: a new one and its next prices."""
from collections.abc import Callable
from datetime import date
from uuid import uuid4

from application.desktop.household_contract import SharedRateEdit
from application.desktop.interfaces import DesktopCatalogueScreenWorkflows
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import meter_groups
from core.service_catalogue import (
    ServiceTariffPlan,
    TariffMeasurementRole,
    zone_role,
)
from presentation.household_display import distinct_labels
from presentation.views import Editor, FormArea

from .feedback import save_action
from .providers import add_locked_provider
from .rates import currency, parse_date, parse_price, price_text, rate_at

MAX_COMPONENTS = 5
DATE_CAPTION = 'Дата застосування (РРРР-ММ-ДД)'
_COMPONENT_FIELDS = ('title', 'kind', 'unit', 'role', 'group', 'zone', 'price')


class _ComponentFields:
    """The changing number of components of a new tariff."""

    def __init__(self, editor: Editor, area: FormArea):
        self.editor = editor
        self.area = area
        self.sections: list[FormArea] = []

    def resize(self, count: int) -> None:
        while len(self.sections) > count:
            section = self.sections.pop()
            for field in _COMPONENT_FIELDS:
                self.editor.take((field, len(self.sections)))
            section.clear()
            section.set_visible(False)
        while len(self.sections) < count:
            self._add(len(self.sections))

    def _add(self, index: int) -> None:
        editor = self.editor
        section = self.area.add_section(f'Складова {index + 1}')
        self.sections.append(section)
        editor.entry(('title', index), 'Назва складової', area=section)
        editor.choice(('kind', index), 'Спосіб розрахунку', [
            (ChargeKind.FIXED.value, 'Фіксована сума'), (ChargeKind.METERED.value, 'За лічильником'),
        ], area=section)
        measured = section.add_section()
        editor.entry(('unit', index), 'Одиниця вимірювання', area=measured)
        editor.entry(('role', index), 'Назва регістра', area=measured)
        editor.entry(('group', index), 'Група лічильника', '1', area=measured,
                     hint='Однакова група використовує один фізичний лічильник.')
        editor.entry(('zone', index), 'Номер зони', '1', area=measured)
        editor.entry(('price', index), 'Ціна', area=section,
                     hint='Залиште поле порожнім, якщо ціну ще не задано.')

        def update_kind() -> None:
            metered = editor.key(('kind', index)) == ChargeKind.METERED.value
            measured.set_visible(metered)
            editor.set_caption(('price', index), 'Ціна, грн за одиницю' if metered else 'Ціна, грн/місяць')

        editor.watch(('kind', index), update_kind)
        update_kind()

    def read(self, effective_from: str) -> tuple[
        tuple[TariffComponentDefinition, ...], tuple[TariffMeasurementRole, ...],
    ]:
        definitions = []
        roles: dict[str, TariffMeasurementRole] = {}
        for index in range(len(self.sections)):
            number = index + 1
            title, unit, role_title = (self.editor.text((field, index)).strip() for field in ('title', 'unit', 'role'))
            if not title:
                raise ValueError(f'Складова {number}: вкажіть назву.')
            kind = ChargeKind(self.editor.key(('kind', index)))
            role_key = None
            if kind is ChargeKind.METERED:
                if not unit or not role_title:
                    raise ValueError(f'Складова {number}: вкажіть одиницю вимірювання та назву регістра.')
                zone = self.editor.text(('zone', index)).strip()
                if not zone.isascii() or not zone.isdecimal() or zone.startswith('0'):
                    raise ValueError(f'Складова {number}: вкажіть додатний номер зони.')
                role_key = zone_role(self.editor.text(('group', index)).strip(), int(zone))
                role = roles.setdefault(role_key, TariffMeasurementRole(role_key, role_title, unit))
                if (role.title, role.unit) != (role_title, unit):
                    raise ValueError('Одна зона повинна мати однакову назву та одиницю вимірювання.')
            rate = TariffRateDefinition(effective_from, parse_price(self.editor.text(('price', index))))
            definitions.append(TariffComponentDefinition(
                str(number), title, kind, unit if role_key else '', role_key, (rate,),
            ))
        return tuple(definitions), tuple(roles.values())


def new_tariff_editor(
    workflows: DesktopCatalogueScreenWorkflows, new_editor: Callable[[str, Callable[[], None]], Editor],
    created: Callable[[str], None], *, today: date,
    service_id: str | None = None, locked_provider_id: str | None = None,
) -> Editor:
    """Create a tariff; created receives its identity."""
    identity = uuid4().hex
    editor = new_editor('Новий тариф', lambda: created(identity))
    services = [item for item in workflows.list_catalog_services() if not item.archived]
    provider_names = distinct_labels([(item.supplier_id, item.name) for item in workflows.list_suppliers()])
    memberships = [item for item in workflows.list_provider_services() if item.active]
    if locked_provider_id is not None:
        offered = {item.catalog_service_id for item in memberships if item.provider_id == locked_provider_id}
        services = [item for item in services if item.catalog_service_id in offered]
    service_names = distinct_labels([(item.catalog_service_id, item.title) for item in services])
    editor.choice('service', 'Послуга', [('', 'Оберіть послугу'), *service_names.items()], service_id)
    if locked_provider_id is None:
        editor.choice('provider', 'Постачальник', [], empty='До послуги ще не додано постачальників.')
    else:
        add_locked_provider(editor, editor.body, locked_provider_id, provider_names)
    editor.entry('name', 'Назва тарифу')
    editor.entry('date', DATE_CAPTION, today.isoformat())
    editor.number('count', 'Кількість складових', lower=1, upper=MAX_COMPONENTS)
    components = _ComponentFields(editor, editor.body.add_section())

    def update_save() -> None:
        if locked_provider_id is None:
            save.set_enabled(bool(editor.selected('provider')))
        else:
            save.set_enabled(editor.selected('service') in service_names and locked_provider_id in provider_names)

    def update_providers() -> None:
        if locked_provider_id is None:
            service = editor.selected('service')
            offers = [(item.provider_id, provider_names[item.provider_id]) for item in memberships
                      if item.catalog_service_id == service and item.provider_id in provider_names]
            if len(offers) == 1:
                editor.replace_choices('provider', offers, offers[0][0])
            else:
                editor.replace_choices('provider', [('', 'Оберіть постачальника'), *offers] if offers else [], '')
        update_save()

    def submit() -> None:
        provider, service = editor.selected('provider'), editor.selected('service')
        if locked_provider_id is not None and (provider != locked_provider_id or service not in service_names):
            raise ValueError('Оберіть доступну послугу цього постачальника.')
        if not provider or not service:
            raise ValueError('Оберіть послугу та постачальника.')
        name = editor.text('name').strip()
        if not name:
            raise ValueError('Вкажіть назву тарифу.')
        definitions, roles = components.read(parse_date(editor.text('date')).isoformat())
        plan = ServiceTariffPlan(identity, provider, service, name, definitions, roles)
        meter_groups(plan)
        workflows.create_service_tariff_plan(plan)

    save = save_action(editor, 'Створити тариф', submit)
    if locked_provider_id is None:
        editor.watch('provider', update_save)
    editor.watch('service', update_providers)
    update_providers()
    editor.watch('count', lambda: components.resize(editor.value('count')))
    components.resize(editor.value('count'))
    return editor


def price_editor(
    workflows: DesktopCatalogueScreenWorkflows, new_editor: Callable[[str], Editor], plan_id: str, *, today: date,
) -> Editor:
    """Change prices from a date; untouched ones follow the prices already saved for it."""
    form = workflows.plan_form(plan_id)
    components = form.plan.components
    editor = new_editor('Змінити тариф')
    editor.entry('date', DATE_CAPTION, today.isoformat())
    edited: set[str] = set()

    def saved_price(component: TariffComponentDefinition, day: date):
        rate = rate_at(component, day)
        return rate.value if rate else None

    def show_saved_prices() -> None:
        try:
            day = parse_date(editor.text('date'))
        except ValueError:
            return
        for component in components:
            if component.key not in edited:
                editor.set_text(component.key, price_text(saved_price(component, day)))

    for component in components:
        editor.entry(component.key, f'{component.title}, {currency(component)}')
        editor.watch(component.key, lambda key=component.key: edited.add(key))
    editor.watch('date', show_saved_prices)
    show_saved_prices()

    def submit() -> None:
        day = parse_date(editor.text('date'))
        changes = []
        for component in components:
            if component.key in edited:
                price = parse_price(editor.text(component.key))
                if price != saved_price(component, day):
                    changes.append(SharedRateEdit(component.key, day.isoformat(), price))
        if changes:
            workflows.confirm_plan(workflows.preview_plan(form, tuple(changes)), False)

    save_action(editor, 'Зберегти зміни', submit)
    return editor
