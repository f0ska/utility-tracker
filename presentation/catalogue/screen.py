"""The catalogue page: services, providers and tariffs behind their tabs."""
from collections.abc import Callable, Mapping, Sequence
from datetime import date

from application.desktop.interfaces import DesktopCatalogueScreenWorkflows
from core.households import HouseholdPlan
from core.metering_records import Supplier
from core.service_catalogue import (
    CatalogService,
    ProviderService,
    ServiceTariffPlan,
    effective_provider_cutoff,
)
from presentation.household_display import distinct_labels
from presentation.views import Card, CardArea, Editor, Filter, PageTabs

from .providers import (
    new_provider_editor,
    provider_cutoff_editor,
    provider_reporting_offset_editor,
    rename_provider_editor,
)
from .rates import UNSET, currency, price_text, rate_at, rate_text, shared_rate_rows
from .services import service_editor
from .shared_plans import RATE_COLUMNS, RATE_HEADERS, new_plan_editor, plan_editor
from .tariffs import new_tariff_editor, price_editor

SERVICES = 'services'
PROVIDERS = 'providers'
TARIFFS = 'tariffs'
_TARIFFS_TITLE = 'Тарифи'
_SHARED_PLANS_TITLE = 'Спільні тарифні плани'
_BACK_CAPTION = '← Назад'


class CatalogueScreen:
    """Shared catalogue pages.

    Older provider actions and shared plans belong to databases that keep plans of built-in service types.
    """

    def __init__(
        self, workflows: DesktopCatalogueScreenWorkflows, view: PageTabs, *, today: Callable[[], date],
        on_changed: Callable[[], None], on_cutoff_changed: Callable[[], None],
        allow_older_provider_actions: bool, shared_plans_allowed: Callable[[], bool],
    ):
        self.workflows = workflows
        self.view = view
        self.today = today
        self.on_changed = on_changed
        self.on_cutoff_changed = on_cutoff_changed
        self.allow_older_provider_actions = allow_older_provider_actions
        self.shared_plans_allowed = shared_plans_allowed
        self._tariff_id: str | None = None
        self._show_shared_plans = False
        self._filters = {'provider': '', 'service': ''}
        self._services = view.add_page(SERVICES, 'Послуги')
        self._providers = view.add_page(PROVIDERS, 'Постачальники')
        self._tariffs = view.add_page(TARIFFS, _TARIFFS_TITLE)

    def show_category(self, key: str) -> None:
        if key == TARIFFS:
            self.open_tariff(None)
        else:
            self.view.show(key)

    def open_tariff(self, plan_id: str | None) -> None:
        """Show the history of a tariff, or the list of tariffs."""
        self._tariff_id = plan_id
        self._show_shared_plans = False
        self.view.show(TARIFFS)
        self.refresh()

    def open_shared_plans(self) -> None:
        self._tariff_id = None
        self._show_shared_plans = True
        self.refresh()

    def _changed(self) -> None:
        self.refresh()
        self.on_changed()

    def _cutoff_changed(self) -> None:
        self.refresh()
        self.on_cutoff_changed()

    def refresh(self) -> None:
        workflows = self.workflows
        services = workflows.list_catalog_services()
        providers = workflows.list_suppliers()
        memberships = workflows.list_provider_services()
        tariffs = workflows.list_service_tariff_plans()
        self._provider_names = distinct_labels([(provider.supplier_id, provider.name) for provider in providers])
        self._service_names = distinct_labels([(service.catalog_service_id, service.title) for service in services])
        linked = {(item.provider_id, item.catalog_service_id) for item in memberships if item.active}
        plans = workflows.list_plans() if self.allow_older_provider_actions else ()
        shared_plans_allowed = self.shared_plans_allowed()
        # Only preset plans store their channel definitions as a JSON object.
        shared_plans = {plan.plan_id: plan for plan in plans
                        if plan.structure_signature.startswith('{')} if shared_plans_allowed else {}
        selectable = {service.catalog_service_id for service in services if not service.archived}
        tariff_providers = {provider_id for provider_id, service_id in linked if service_id in selectable}
        self._render_services(services, linked)
        self._render_providers(providers, memberships, tariffs, plans, tariff_providers)
        self._show_shared_plans = self._show_shared_plans and shared_plans_allowed
        selected = next((plan for plan in tariffs if plan.plan_id == self._tariff_id), None)
        if self._show_shared_plans:
            self._render_shared_plans(shared_plans, {plan.plan_id for plan in tariffs})
        elif selected is not None:
            self._render_tariff_history(selected, shared_plans)
        else:
            self._render_tariffs(tariffs, shared_plans, can_create=bool(tariff_providers))

    # Services

    def _render_services(self, services: Sequence[CatalogService], linked: set[tuple[str, str]]) -> None:
        page = self._services
        page.start('Послуги')
        page.add_command('create', 'Додати послугу', self.edit_service, role='primary')
        if not services:
            page.add_text('Послуг ще немає.')
        for service in sorted(services, key=lambda record: record.title.casefold()):
            service_id = service.catalog_service_id
            names = sorted(name for provider_id, name in self._provider_names.items()
                           if (provider_id, service_id) in linked)
            card = page.add_card(service.title, compact=True)
            card.add_text(', '.join(names) or 'Постачальників не додано.')
            if service.archived:
                card.add_text('Архівовано')
                continue
            card.add_menu_command((service_id, 'edit'), 'Редагувати',
                                  lambda record=service: self.edit_service(record))
            card.add_menu_command((service_id, 'tariff'), 'Додати тариф',
                                  lambda key=service_id: self.new_tariff(service_id=key), enabled=bool(names))

    def edit_service(
        self, service: CatalogService | None = None, *, locked_provider_id: str | None = None,
    ) -> Editor:
        def saved() -> None:
            self.view.show(SERVICES if locked_provider_id is None else PROVIDERS)
            self._changed()

        page = self._services if locked_provider_id is None else self._providers
        return service_editor(self.workflows, lambda title: page.new_editor(title, saved), service,
                              locked_provider_id=locked_provider_id)

    # Providers

    def _render_providers(
        self, providers: Sequence[Supplier], memberships: Sequence[ProviderService],
        tariffs: Sequence[ServiceTariffPlan], plans: Sequence[HouseholdPlan], tariff_providers: set[str],
    ) -> None:
        page = self._providers
        page.start('Постачальники')
        if self.allow_older_provider_actions:
            page.add_command('create', 'Додати постачальника', self.new_provider, role='primary')
        elif not providers:
            page.add_text('Додайте постачальника під час створення послуги.')
        offered, legacy_tariffs, household_plans = self._older_provider_records(tariffs, plans)
        for provider in sorted(providers, key=lambda record: self._provider_names[record.supplier_id].casefold()):
            provider_id = provider.supplier_id
            card = page.add_card(self._provider_names[provider_id], compact=True, long_menu=True)
            card.add_menu_command((provider_id, 'rename'), 'Редагувати назву',
                                  lambda record=provider: self.rename_provider(record))
            card.add_menu_command((provider_id, 'reporting_offset'), 'Дата відкриття подання показників',
                                  lambda record=provider: self.edit_reporting_offset(record))
            card.add_menu_command((provider_id, 'service'), 'Додати послугу',
                                  lambda key=provider_id: self.edit_service(locked_provider_id=key))
            card.add_menu_command((provider_id, 'tariff'), 'Додати тариф',
                                  lambda key=provider_id: self.new_tariff(locked_provider_id=key),
                                  enabled=provider_id in tariff_providers)
            names = {plan.plan_id: plan.name for plan in tariffs if plan.provider_id == provider_id}
            names |= {plan_id: name for plan_id, name in legacy_tariffs.get(provider_id, ()) if plan_id not in names}
            for name in distinct_labels(list(names.items())).values():
                card.add_text(f'Тариф: {name}')
            related = [member for member in memberships if member.provider_id == provider_id]
            self._add_availability(card, provider_id, related, has_offerings=provider_id in offered)
            if shared := household_plans.get(provider_id):
                card.add_text('Тарифні плани осель: ' + ', '.join(distinct_labels(shared).values()))

    def _older_provider_records(
        self, tariffs: Sequence[ServiceTariffPlan], plans: Sequence[HouseholdPlan],
    ) -> tuple[set[str], dict[str, list[tuple[str, str]]], dict[str, list[tuple[str, str]]]]:
        """Providers with older offerings, the tariffs of these offerings, and household plans, by provider."""
        if not self.allow_older_provider_actions:
            return set(), {}, {}
        owners = {item.offering_id: item.provider_id for item in self.workflows.list_provider_offerings()}
        legacy_tariffs: dict[str, list[tuple[str, str]]] = {}
        linked = {plan.plan_id for plan in tariffs}
        for plan in self.workflows.list_utility_plans():
            linked.add(plan.plan_id)
            legacy_tariffs.setdefault(owners[plan.offering_id], []).append((plan.plan_id, plan.name))
        household_plans: dict[str, list[tuple[str, str]]] = {}
        for plan in plans:
            if plan.supplier_id is not None and plan.plan_id not in linked:
                household_plans.setdefault(plan.supplier_id, []).append((plan.plan_id, plan.name))
        return set(owners.values()), legacy_tariffs, household_plans

    def _add_availability(
        self, card: Card, provider_id: str, related: Sequence[ProviderService], *, has_offerings: bool,
    ) -> None:
        """List the services of a provider and offer to end those that still go on."""
        provider_name = self._provider_names[provider_id]
        cutoffs = self.workflows.list_provider_cutoffs()
        recorded = {cutoff.catalog_service_id: cutoff.cutoff_month for cutoff in cutoffs
                    if cutoff.provider_id == provider_id}
        own_end = recorded.get(None)
        if own_end is not None:
            card.add_text(f'Постачальник припиняє роботу з {own_end}.')
        if own_end is None or any(member.catalog_service_id not in recorded for member in related):
            card.add_menu_separator()
        if own_end is None:
            card.add_menu_command(
                (provider_id, 'cutoff'), 'Припинити роботу постачальника',
                lambda: self.end_availability(provider_id, provider_name), destructive=True,
            )
        if not related and not has_offerings:
            card.add_text('Послуг не додано.')
        for member in sorted(related, key=lambda item: self._service_names[item.catalog_service_id].casefold()):
            service_id = member.catalog_service_id
            service_name = self._service_names[service_id]
            suffix = '' if member.active else ' · підключення вимкнено'
            card.add_text(f'Послуга: {service_name}{suffix}')
            service_end = recorded.get(service_id)
            if service_end is not None:
                card.add_text(f'Окреме припинення пропозиції з {service_end}.')
            effective = effective_provider_cutoff(cutoffs, provider_id, service_id)
            if effective is not None and effective != service_end:
                card.add_text(f'Пропозиція недоступна з {effective}.')
            if service_end is None:
                card.add_menu_command(
                    (provider_id, 'cutoff', service_id), f'Припинити пропозицію «{service_name}»',
                    lambda key=service_id, name=service_name:
                    self.end_availability(provider_id, provider_name, key, name),
                    destructive=True,
                )

    def new_provider(self) -> Editor:
        return new_provider_editor(self.workflows, lambda title: self._providers.new_editor(title, self._changed))

    def rename_provider(self, provider: Supplier) -> Editor:
        return rename_provider_editor(
            self.workflows, lambda title: self._providers.new_editor(title, self.refresh), provider,
        )

    def edit_reporting_offset(self, provider: Supplier) -> Editor:
        return provider_reporting_offset_editor(
            self.workflows, lambda title: self._providers.new_editor(title, self._changed), provider,
        )

    def end_availability(
        self, provider_id: str, provider_name: str, service_id: str | None = None, service_name: str | None = None,
    ) -> Editor:
        return provider_cutoff_editor(
            self.workflows, lambda title: self._providers.new_editor(title, self._cutoff_changed),
            provider_id, provider_name, service_id, service_name,
        )

    # Tariffs

    def _render_tariffs(
        self, tariffs: Sequence[ServiceTariffPlan], shared_plans: Mapping[str, HouseholdPlan], *, can_create: bool,
    ) -> None:
        page = self._tariffs
        page.start(_TARIFFS_TITLE)
        page.add_command('create', 'Новий тариф', self.new_tariff, role='primary', enabled=can_create)
        if self.shared_plans_allowed():
            page.add_command('shared', _SHARED_PLANS_TITLE, self.open_shared_plans)
        if not tariffs:
            page.add_text('Тарифів ще немає.')
            return

        def choose(key: str, selected: str) -> None:
            self._filters[key] = selected
            show()

        names = {'provider': self._provider_names, 'service': self._service_names}
        for key, chosen in self._filters.items():
            if chosen not in names[key]:
                self._filters[key] = ''
        results = page.add_filtered_cards('Фільтри', (
            Filter('provider', 'Постачальник', [('', 'Усі постачальники'), *self._provider_names.items()],
                   self._filters['provider']),
            Filter('service', 'Послуга', [('', 'Усі послуги'), *self._service_names.items()],
                   self._filters['service']),
        ), choose)

        def show() -> None:
            chosen = [names[key][selected] for key, selected in self._filters.items() if selected]
            results.set_summary(f'Активних: {len(chosen)}', ' · '.join(chosen) or 'Усі записи', active=bool(chosen))
            results.clear()
            shown = [plan for plan in tariffs if self._filters['provider'] in ('', plan.provider_id)
                     and self._filters['service'] in ('', plan.catalog_service_id)]
            for plan in sorted(shown, key=lambda item: item.name.casefold()):
                self._add_tariff(results, plan, shared_plans)
            if not shown:
                results.add_text('Тарифів за цими фільтрами немає.')

        show()

    def _owner_text(self, plan: ServiceTariffPlan) -> str:
        return f'{self._provider_names[plan.provider_id]} · {self._service_names[plan.catalog_service_id]}'

    def _add_tariff(
        self, area: CardArea, plan: ServiceTariffPlan, shared_plans: Mapping[str, HouseholdPlan],
    ) -> None:
        plan_id = plan.plan_id
        card = area.add_card(plan.name, compact=True)
        card.add_menu_command((plan_id, 'prices'), 'Змінити тариф', lambda: self.edit_prices(plan_id))
        if plan_id in shared_plans:
            card.add_menu_command((plan_id, 'plan'), 'Редагувати / копіювати', lambda: self.edit_plan(plan_id))
        card.add_menu_separator()
        card.add_menu_command((plan_id, 'history'), 'Історія змін', lambda: self.open_tariff(plan_id))
        card.add_text(self._owner_text(plan))
        today = self.today()
        for component in plan.components:
            card.add_text(f'{component.title}: {rate_text(component, rate_at(component, today))}')
        planned = [(rate.effective_from, component, rate) for component in plan.components
                   for rate in component.rates if rate.effective_from > today.isoformat()]
        if planned:
            next_day = min(day for day, _component, _rate in planned)
            card.add_text(f'Заплановано з {next_day}')
            for day, component, rate in planned:
                if day == next_day:
                    card.add_text(f'{component.title}: {rate_text(component, rate)}')

    def _render_tariff_history(
        self, plan: ServiceTariffPlan, shared_plans: Mapping[str, HouseholdPlan],
    ) -> None:
        page, plan_id = self._tariffs, plan.plan_id
        page.start(plan.name, parent_title=_TARIFFS_TITLE)
        page.add_text(self._owner_text(plan))
        page.add_command('back', _BACK_CAPTION, lambda: self.open_tariff(None))
        page.add_menu_command((plan_id, 'prices'), 'Змінити тариф', lambda: self.edit_prices(plan_id))
        if plan_id in shared_plans:
            page.add_menu_command((plan_id, 'plan'), 'Редагувати / копіювати', lambda: self.edit_plan(plan_id))
        titles = distinct_labels([(component.key, component.title) for component in plan.components])
        for component in plan.components:
            card = page.add_card(titles[component.key])
            card.add_text(f'Чинна ціна: {rate_text(component, rate_at(component, self.today()))}')
            if not component.rates:
                card.add_text('Історії цін ще немає')
                continue
            card.add_table(
                ('Діє з', 'Ціна', 'Одиниця'),
                [(rate.effective_from, UNSET if rate.value is None else price_text(rate.value), currency(component))
                 for rate in sorted(component.rates, key=lambda item: item.effective_from, reverse=True)],
                numeric_columns=(1,), expanding_columns=(0,),
            )

    def new_tariff(self, *, service_id: str | None = None, locked_provider_id: str | None = None) -> Editor:
        def created(plan_id: str) -> None:
            self.open_tariff(plan_id)
            self.on_changed()

        return new_tariff_editor(
            self.workflows, self._tariffs.new_editor, created, today=self.today(),
            service_id=service_id, locked_provider_id=locked_provider_id,
        )

    def edit_prices(self, plan_id: str) -> Editor:
        return price_editor(self.workflows, lambda title: self._tariffs.new_editor(title, self.refresh), plan_id,
                            today=self.today())

    # Plans shared by households

    def _render_shared_plans(self, shared_plans: Mapping[str, HouseholdPlan], provider_tariffs: set[str]) -> None:
        page = self._tariffs
        page.start(_SHARED_PLANS_TITLE, parent_title=_TARIFFS_TITLE)
        page.add_command('back', _BACK_CAPTION, lambda: self.open_tariff(None))
        page.add_command('create', 'Новий план', self.new_plan, role='primary')
        for plan_id, plan in shared_plans.items():
            if plan_id in provider_tariffs:
                continue
            card = page.add_card(plan.name, compact=True)
            card.add_menu_command((plan_id, 'plan'), 'Редагувати / копіювати',
                                  lambda key=plan_id: self.edit_plan(key))
            card.add_table(RATE_HEADERS, shared_rate_rows(plan), **RATE_COLUMNS)

    def new_plan(self) -> Editor | None:
        context = self.workflows.context
        if context is None or not self.shared_plans_allowed():
            return None
        return new_plan_editor(self.workflows, self._new_plan_form, context)

    def edit_plan(self, plan_id: str) -> Editor | None:
        if not self.shared_plans_allowed():
            return None
        return plan_editor(self.workflows, self._new_plan_form, plan_id, today=self.today())

    def _new_plan_form(self, title: str) -> Editor:
        return self._tariffs.new_editor(title, self._changed)
