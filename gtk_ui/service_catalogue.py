"""GTK editor for the shared service, provider and tariff catalogue."""
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from gi.repository import Gtk, Pango

from application.catalogue_storage import CatalogServiceCommand
from application.desktop.household_contract import SharedRateEdit
from application.desktop.interfaces import DesktopCatalogueScreenWorkflows
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    meter_groups,
    physical_role_key,
    validate_month,
)
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ServiceTariffPlan,
    TariffMeasurementRole,
    effective_provider_cutoff,
)
from gtk_ui.catalogue_editors import (
    CatalogueEditors,
    locked_provider,
    shared_rate_table,
)
from gtk_ui.controls import KeyDropDown, OverflowMenu, label
from gtk_ui.form_style import (
    FormPage,
    action,
    actions,
    card_header,
    choice_row,
    component_count_spinner,
    content_card,
    details_table,
    entry_row,
    field_row,
    section,
)
from gtk_ui.households.page import HouseholdEditor
from presentation.catalogue_feedback import catalogue_error_message
from presentation.household_display import distinct_labels


def _effective_date(text: str) -> date:
    try:
        result = date.fromisoformat(text)
        if result.isoformat() == text:
            return result
    except ValueError:
        pass
    raise ValueError('Вкажіть дату у форматі РРРР-ММ-ДД.')


def _price(text: str) -> Decimal:
    try:
        value = Decimal(text.strip().replace(',', '.'))
        if value.is_finite() and value >= 0:
            return value
    except InvalidOperation:
        pass
    raise ValueError('Вкажіть невід’ємну числову ціну.')


def _rate_at(component: TariffComponentDefinition, day: date) -> TariffRateDefinition | None:
    applicable = [rate for rate in component.rates if rate.effective_from <= day.isoformat()]
    return max(applicable, key=lambda rate: rate.effective_from, default=None)


def _price_text(value: Decimal | None) -> str:
    return '' if value is None else format(value, 'f')


def _rate_text(component: TariffComponentDefinition, rate: TariffRateDefinition | None) -> str:
    if rate is None or rate.value is None:
        return 'не задано'
    return f'{_price_text(rate.value)} грн/{component.unit or "місяць"}'


def _record_card(title, menu=None):
    card = content_card()
    card.set_margin_top(24)
    header = card_header(title)
    if menu is not None:
        header.append(menu)
    card.append(header)
    return card


class GtkCatalogue:
    def __init__(
        self, workflows: DesktopCatalogueScreenWorkflows, *, today: Callable[[], date],
        on_cutoff_changed: Callable[[], None] | None = None,
        allow_older_provider_actions: bool = False,
        shared_plans_allowed: Callable[[], bool] = lambda: False,
        on_shared_plan_changed: Callable[[], None] | None = None,
    ):
        self.workflows = workflows
        self.today = today
        self.on_cutoff_changed = on_cutoff_changed
        self.allow_older_provider_actions = allow_older_provider_actions
        self.shared_plans_allowed = shared_plans_allowed
        self.on_shared_plan_changed = on_shared_plan_changed
        self.editors = CatalogueEditors(workflows, self._retained_editor)
        self._show_shared_plans = False
        self.widget = Gtk.Notebook(scrollable=True)
        self.widget.add_css_class('catalogue-notebook')
        self.pages = {}
        for key, title in (('services', 'Послуги'), ('providers', 'Постачальники'), ('tariffs', 'Тарифи')):
            host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.widget.append_page(host, Gtk.Label(label=title))
            self.pages[key] = host
        self._tariff_id: str | None = None
        self._provider_filter = ''
        self._service_filter = ''

    def show_category(self, key):
        if key == "tariffs":
            self._open_tariff(None)
        else:
            self.widget.set_current_page(self.widget.page_num(self.pages[key]))

    def _page(self, key: str, title: str, *, parent_title: str | None = None):
        host = self.pages[key]
        if child := host.get_first_child():
            host.remove(child)
        toolbar = actions()
        page = FormPage(title, heading_actions=toolbar, parent_title=parent_title)
        host.append(page.widget)
        return page, toolbar

    @staticmethod
    def _choice(group, title, items, selected=None, empty='Немає доступних варіантів'):
        control = KeyDropDown()
        control.replace_choices(items, selected)
        choice_row(group, title, control, empty)
        return control

    def _editor(self, title, changed):
        parent = self.widget.get_root()
        return HouseholdEditor(title, changed, parent if isinstance(parent, Gtk.Window) else None)

    def _retained_editor(self, title):
        return self._editor(title, self._retained_changed)

    def _retained_changed(self):
        self.refresh()
        self._notify_catalogue_changed()

    def _notify_catalogue_changed(self):
        if self.on_shared_plan_changed is not None:
            self.on_shared_plan_changed()

    def _present_shared_editor(self, open_editor):
        if self.shared_plans_allowed():
            open_editor().window.present()

    @staticmethod
    def _save(editor, title, callback):
        def submit():
            try:
                callback()
            except HouseholdConflictError:
                raise ValueError('Дані змінилися. Відкрийте форму знову.') from None
            except ValueError as error:
                raise ValueError(catalogue_error_message(error)) from error

        return editor.action(title, submit)

    def refresh(self):
        catalogue_services = self.workflows.list_catalog_services()
        providers = self.workflows.list_suppliers()
        memberships = self.workflows.list_provider_services()
        tariffs = self.workflows.list_service_tariff_plans()
        provider_names = distinct_labels([(provider.supplier_id, provider.name) for provider in providers])
        service_names = distinct_labels([(service.catalog_service_id, service.title) for service in catalogue_services])
        linked = {(item.provider_id, item.catalog_service_id) for item in memberships if item.active}
        self._render_services(catalogue_services, provider_names, linked)
        plans = self.workflows.list_plans() if self.allow_older_provider_actions else ()
        # Only preset plans store their channel definitions as a JSON object.
        shared_plans = {plan.plan_id: plan for plan in plans
                        if plan.structure_signature.startswith('{')} if self.shared_plans_allowed() else {}
        available_service_ids = {service.catalog_service_id for service in catalogue_services if not service.archived}
        tariff_providers = {provider_id for provider_id, service_id in linked
                            if service_id in available_service_ids}
        self._render_providers(providers, provider_names, service_names, memberships, tariffs, plans, tariff_providers)
        if not self.shared_plans_allowed():
            self._show_shared_plans = False
        if self._show_shared_plans:
            self._render_shared_plans(shared_plans, tariffs)
        else:
            self._render_tariffs(tariffs, provider_names, service_names, bool(tariff_providers), shared_plans)

    def _render_services(self, services, provider_names, linked):
        page, toolbar = self._page('services', 'Послуги')
        action(toolbar, 'Додати послугу', self._edit_service, 'btn-primary')
        if not services:
            page.header.append(label('Послуг ще немає.'))
        for service in sorted(services, key=lambda record: record.title.casefold()):
            names = sorted(provider_names[provider_id] for provider_id in provider_names
                           if (provider_id, service.catalog_service_id) in linked)
            menu = None
            if not service.archived:
                menu = OverflowMenu(card=True)
                menu.add_action('Редагувати', lambda record=service: self._edit_service(record))
                menu.add_action('Додати тариф', lambda identity=service.catalog_service_id: self._new_tariff(identity),
                                enabled=bool(names))
            card = _record_card(service.title, menu)
            page.body.append(card)
            card.append(label(', '.join(names) or 'Постачальників не додано.'))
            if service.archived:
                card.append(label('Архівовано'))

    def _render_providers(self, providers, provider_names, service_names, memberships, tariffs, plans, tariff_providers):
        page, toolbar = self._page('providers', 'Постачальники')
        cutoffs = self.workflows.list_provider_cutoffs()
        recorded = {(cutoff.provider_id, cutoff.catalog_service_id): cutoff.cutoff_month for cutoff in cutoffs}
        show_legacy = self.allow_older_provider_actions
        if show_legacy:
            action(toolbar, 'Додати постачальника', lambda: self.editors.new_provider().window.present(), 'btn-primary')
            offerings = self.workflows.list_provider_offerings()
            explicit_plans = self.workflows.list_utility_plans()
            linked_ids = {plan.plan_id for plan in (*tariffs, *explicit_plans)}
        else:
            offerings, explicit_plans, linked_ids = (), (), set()
            if not providers:
                page.header.append(label('Додайте постачальника під час створення послуги.'))
        for provider in sorted(providers, key=lambda record: provider_names[record.supplier_id].casefold()):
            provider_id = provider.supplier_id
            provider_name = provider_names[provider_id]
            menu = OverflowMenu(card=True, scrollable=True)
            group = _record_card(provider_name, menu)
            page.body.append(group)
            menu.add_action('Редагувати назву', lambda record=provider: self._rename_provider(record))
            menu.add_action('Додати послугу', lambda key=provider_id: self._edit_service(locked_provider_id=key))
            menu.add_action('Додати тариф', lambda key=provider_id: self._new_tariff(locked_provider_id=key),
                            enabled=provider_id in tariff_providers)
            related_offering_ids = {item.offering_id for item in offerings if item.provider_id == provider_id}
            tariff_names = {plan.plan_id: plan.name for plan in tariffs if plan.provider_id == provider_id}
            for plan in explicit_plans:
                if plan.offering_id in related_offering_ids:
                    tariff_names.setdefault(plan.plan_id, plan.name)
            for name in distinct_labels(list(tariff_names.items())).values():
                group.append(label(f'Тариф: {name}'))

            provider_cutoff = recorded.get((provider_id, None))
            if provider_cutoff is not None:
                group.append(label(f'Постачальник припиняє роботу з {provider_cutoff}.'))
            related = sorted((member for member in memberships if member.provider_id == provider_id),
                             key=lambda member: service_names[member.catalog_service_id].casefold())
            if provider_cutoff is None or any((provider_id, member.catalog_service_id) not in recorded
                                              for member in related):
                menu.add_separator()
            if provider_cutoff is None:
                menu.add_action('Припинити роботу постачальника',
                                lambda key=provider_id, name=provider_name: self._close_availability(key, name),
                                destructive=True)
            if not related and not related_offering_ids:
                group.append(label('Послуг не додано.'))
            for member in related:
                service_id = member.catalog_service_id
                service_name = service_names[service_id]
                caption = service_name if member.active else f'{service_name} · підключення вимкнено'
                group.append(label(f'Послуга: {caption}'))
                effective = effective_provider_cutoff(cutoffs, provider_id, service_id)
                own_cutoff = recorded.get((provider_id, service_id))
                if own_cutoff is not None:
                    group.append(label(f'Окреме припинення пропозиції з {own_cutoff}.'))
                if effective is not None and effective != own_cutoff:
                    group.append(label(f'Пропозиція недоступна з {effective}.'))
                if own_cutoff is None:
                    menu.add_action(f'Припинити пропозицію «{service_name}»',
                                    lambda key=provider_id, name=provider_name, sid=service_id, title=service_name:
                                    self._close_availability(key, name, sid, title), destructive=True)

            if show_legacy:
                preset_names = distinct_labels([(plan.plan_id, plan.name) for plan in plans
                                                if plan.supplier_id == provider_id and plan.plan_id not in linked_ids])
                if preset_names:
                    group.append(label('Тарифні плани осель: ' + ', '.join(preset_names.values())))

    def _rename_provider(self, provider):
        editor = self._editor('Редагувати назву постачальника', self.refresh)
        editor.entry('name', 'Назва', provider.name)

        def submit():
            try:
                self.workflows.rename_provider(provider.supplier_id, provider.name, editor.text('name'))
            except HouseholdConflictError:
                raise ValueError('Дані постачальника змінилися. Закрийте й відкрийте форму знову.') from None
            except HouseholdError:
                raise ValueError('Вкажіть назву постачальника.') from None

        editor.action('Зберегти назву', submit)
        editor.window.present()

    def _close_availability(self, provider_id, provider_name, service_id=None, service_name=None):
        title = 'Припинити роботу постачальника' if service_id is None else 'Припинити пропозицію'

        def changed():
            self.refresh()
            if self.on_cutoff_changed is not None:
                self.on_cutoff_changed()

        editor = self._editor(title, changed)
        editor.box.append(label(provider_name if service_name is None else f'{provider_name} · {service_name}'))
        month = editor.entry('cutoff', 'Перший місяць без послуги (РРРР-ММ)')
        summary = label('')
        summary.set_visible(False)
        editor.box.append(summary)
        prepared = None

        def invalidate(*_args):
            nonlocal prepared
            prepared = None
            summary.set_visible(False)
            confirm.set_sensitive(False)

        def preview():
            nonlocal prepared
            invalidate()
            raw_month = month.get_text().strip()
            try:
                validate_month(raw_month)
                cutoff = ProviderCutoff(provider_id, service_id, raw_month)
            except ValueError:
                raise ValueError('Вкажіть перший місяць без послуги у форматі РРРР-ММ.') from None
            try:
                prepared = self.workflows.prepare_provider_cutoff(cutoff)
            except ValueError as error:
                raise ValueError(catalogue_error_message(error)) from error
            impact = [
                f'{item.household_name} · {item.service_title} · з {item.first_affected_month}'
                for item in prepared.affected
            ]
            summary.set_text('\n'.join([
                f'Перший місяць без послуги: {raw_month}.',
                *(impact or ['Немає підключень, яких стосується ця зміна.']),
            ]))
            summary.set_visible(True)
            confirm.set_sensitive(True)

        def commit():
            if not editor.window.get_visible():
                return
            if prepared is None or prepared.cutoff.cutoff_month != month.get_text().strip():
                raise ValueError('Перевірте місяць і наслідки припинення.')
            try:
                self.workflows.commit_provider_cutoff(prepared)
            except HouseholdConflictError:
                invalidate()
                raise ValueError('Підключення або дані каталогу змінилися. Повторіть перевірку.') from None
            except ValueError as error:
                raise ValueError(catalogue_error_message(error)) from error

        editor.action('Перевірити', preview, close=False)
        confirm = editor.action('Підтвердити припинення', commit, style='btn-danger')
        confirm.set_sensitive(False)
        month.connect('changed', invalidate)
        editor.window.present()

    def _open_tariff(self, identity: str | None):
        self._tariff_id = identity
        self._show_shared_plans = False
        self.widget.set_current_page(2)
        self.refresh()

    def _open_shared_plans(self):
        self._tariff_id = None
        self._show_shared_plans = True
        self.refresh()

    def _render_shared_plans(self, shared_plans, tariffs):
        page, toolbar = self._page('tariffs', 'Спільні тарифні плани', parent_title='Тарифи')
        action(toolbar, '← Назад', lambda: self._open_tariff(None))
        action(toolbar, 'Новий план', lambda: self._present_shared_editor(self.editors.new_plan), 'btn-primary')
        canonical_ids = {plan.plan_id for plan in tariffs}
        for plan in shared_plans.values():
            if plan.plan_id not in canonical_ids:
                menu = OverflowMenu(card=True)
                self._shared_plan_action(menu, plan.plan_id)
                card = _record_card(plan.name, menu)
                card.append(shared_rate_table(plan))
                page.body.append(card)

    def _shared_plan_action(self, menu, plan_id):
        menu.add_action('Редагувати / копіювати',
                        lambda: self._present_shared_editor(lambda: self.editors.edit_plan(plan_id)))

    def _tariff_menu(self, plan_id, shared_plans, *, card=False):
        menu = OverflowMenu(card=card)
        menu.add_action('Змінити тариф', lambda: self._edit_prices(plan_id))
        if plan_id in shared_plans:
            self._shared_plan_action(menu, plan_id)
        if card:
            menu.add_separator()
            menu.add_action('Історія змін', lambda: self._open_tariff(plan_id))
        return menu

    def _tariff_filters(self, page, provider_names, service_names):
        card = content_card()
        card.set_margin_top(24)
        page.body.append(card)
        header = Gtk.Box(spacing=16)
        card.append(header)

        status = Gtk.Box(spacing=8, hexpand=True, valign=Gtk.Align.CENTER)
        header.append(status)
        title = label('Фільтри')
        title.add_css_class('card-title')
        count = label('')
        count.add_css_class('filter-count')
        summary = label('')
        summary.add_css_class('dim-label')
        summary.set_width_chars(1)
        for widget in (title, count, summary):
            status.append(widget)

        fields = Gtk.Box(spacing=16, homogeneous=True, visible=False)
        card.append(fields)
        providers, services = section(), section()
        fields.append(providers)
        fields.append(services)
        provider = self._choice(providers, 'Постачальник', [('', 'Усі постачальники'), *provider_names.items()], self._provider_filter)
        service = self._choice(services, 'Послуга', [('', 'Усі послуги'), *service_names.items()], self._service_filter)

        commands = actions()
        commands.set_margin_top(0)
        commands.set_valign(Gtk.Align.CENTER)
        header.append(commands)

        def reset_filters():
            provider.set_selected_key('')
            service.set_selected_key('')

        reset = action(commands, 'Скинути', reset_filters)
        toggle = Gtk.ToggleButton()
        toggle.add_css_class('btn-primary-soft')
        caption = Gtk.Label()
        chevron = Gtk.Image(pixel_size=16)
        toggle_contents = Gtk.Box(spacing=8)
        toggle_contents.append(caption)
        toggle_contents.append(chevron)
        toggle.set_child(toggle_contents)
        commands.append(toggle)

        def update_expansion(*_args):
            expanded = toggle.get_active()
            fields.set_visible(expanded)
            text = 'Згорнути' if expanded else 'Розгорнути'
            caption.set_text(text)
            chevron.set_from_icon_name('pan-up-symbolic' if expanded else 'pan-down-symbolic')
            toggle.update_property([Gtk.AccessibleProperty.LABEL], [text])
            # GTK reads the expanded state from an integer GValue.
            toggle.update_state([Gtk.AccessibleState.EXPANDED], [int(expanded)])

        def update_summary(*_args):
            selections = [names[key] for control, names in ((provider, provider_names), (service, service_names))
                          if (key := control.get_selected_key())]
            count.set_text(f'Активних: {len(selections)}')
            summary.set_text(' · '.join(selections) or 'Усі записи')
            reset.set_sensitive(bool(selections))

        toggle.connect('toggled', update_expansion)
        provider.connect('notify::selected', update_summary)
        service.connect('notify::selected', update_summary)
        update_expansion()
        update_summary()
        return provider, service

    def _render_tariffs(self, tariffs, provider_names, service_names, can_create_tariff, shared_plans):
        day = self.today()
        selected = next((plan for plan in tariffs if plan.plan_id == self._tariff_id), None)
        if selected:
            page, toolbar = self._page('tariffs', selected.name, parent_title='Тарифи')
            self._render_tariff_detail(page, toolbar, selected, day, provider_names, service_names, shared_plans)
            return

        page, toolbar = self._page('tariffs', 'Тарифи')
        action(toolbar, 'Новий тариф', self._new_tariff, 'btn-primary').set_sensitive(can_create_tariff)
        if self.shared_plans_allowed():
            action(toolbar, 'Спільні тарифні плани', self._open_shared_plans)
        if not tariffs:
            page.header.append(label('Тарифів ще немає.'))
            return
        provider, service = self._tariff_filters(page, provider_names, service_names)
        results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.body.append(results)

        def render(*_args):
            self._provider_filter = provider.get_selected_key() or ''
            self._service_filter = service.get_selected_key() or ''
            while child := results.get_first_child():
                results.remove(child)
            for tariff in sorted(tariffs, key=lambda plan: plan.name.casefold()):
                if self._provider_filter and self._provider_filter != tariff.provider_id:
                    continue
                if self._service_filter and self._service_filter != tariff.catalog_service_id:
                    continue
                menu = self._tariff_menu(tariff.plan_id, shared_plans, card=True)
                group = _record_card(tariff.name, menu)
                results.append(group)
                group.append(label(f'{provider_names[tariff.provider_id]} · {service_names[tariff.catalog_service_id]}'))
                for component in tariff.components:
                    group.append(label(f'{component.title}: {_rate_text(component, _rate_at(component, day))}'))
                future = [rate.effective_from for component in tariff.components
                          for rate in component.rates if rate.effective_from > day.isoformat()]
                if future:
                    next_day = min(future)
                    group.append(label(f'Заплановано з {next_day}'))
                    for component in tariff.components:
                        for rate in component.rates:
                            if rate.effective_from == next_day:
                                group.append(label(f'{component.title}: {_rate_text(component, rate)}'))
            if results.get_first_child() is None:
                empty = label('Тарифів за цими фільтрами немає.')
                empty.set_margin_top(24)
                results.append(empty)

        provider.connect('notify::selected', render)
        service.connect('notify::selected', render)
        render()

    def _render_tariff_detail(self, page, toolbar, tariff, day, provider_names, service_names, shared_plans):
        page.header.append(label(f'{provider_names[tariff.provider_id]} · {service_names[tariff.catalog_service_id]}'))
        action(toolbar, '← Назад', lambda: self._open_tariff(None))
        toolbar.append(self._tariff_menu(tariff.plan_id, shared_plans))
        titles = distinct_labels([(component.key, component.title) for component in tariff.components])
        for component in tariff.components:
            group = page.add_section(titles[component.key])
            current = _rate_at(component, day)
            group.append(label(f'Чинна ціна: {_rate_text(component, current)}'))
            if component.rates:
                rows = [(rate.effective_from, _price_text(rate.value) if rate.value is not None else 'не задано',
                         f'грн/{component.unit or "місяць"}')
                        for rate in sorted(component.rates, key=lambda item: item.effective_from, reverse=True)]
                group.append(details_table(('Діє з', 'Ціна', 'Одиниця'), rows,
                                           numeric_columns=(1,), expanding_columns=(0,)))
            else:
                group.append(label('Історії цін ще немає'))

    def _edit_service(self, service: CatalogService | None = None, *, locked_provider_id: str | None = None):
        identity = service.catalog_service_id if service else uuid4().hex
        def changed():
            self.widget.set_current_page(1 if locked_provider_id is not None else 0)
            self._retained_changed()

        editor = self._editor('Редагувати послугу' if service else 'Нова послуга', changed)
        title = editor.entry('title', 'Назва послуги', service.title if service else '')
        membership = {record.provider_id: record.active for record in
                      self.workflows.list_provider_services(catalog_service_id=identity)} if service else {}
        names = distinct_labels([(provider.supplier_id, provider.name) for provider in self.workflows.list_suppliers()])
        providers = editor.page.add_section('Постачальники')
        editor.page.body.reorder_child_after(editor.actions, providers)
        existing, pending = {}, []
        if locked_provider_id is not None:
            locked_provider(providers, locked_provider_id, names)
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        providers.append(controls)
        provider_name = entry_row(providers, 'Назва нового постачальника')
        footer = actions()
        providers.append(footer)

        def update_save(*_args):
            selected = locked_provider_id in names or any(check.get_active() for check in existing.values()) or any(
                check.get_active() for _name, check in pending
            )
            context_available = locked_provider_id is None or locked_provider_id in names
            save.set_sensitive(context_available and bool(title.get_text().strip()) and (service is not None or selected))

        def provider_caption(text):
            return Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)

        def provider_check(text, *, active=False):
            check = Gtk.CheckButton(label=text, active=active)
            caption = check.get_last_child()
            if isinstance(caption, Gtk.Label):
                caption.set_wrap(True)
                caption.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            check.connect('toggled', update_save)
            controls.append(check)
            return check

        for provider_id, name in sorted(names.items(), key=lambda item: item[1].casefold()):
            if provider_id == locked_provider_id:
                continue
            if provider_id in membership:
                state = 'підключено' if membership[provider_id] else 'вимкнено'
                controls.append(provider_caption(f'{name} · {state}'))
            else:
                existing[provider_id] = provider_check(name)

        def add_draft(*_args):
            name = provider_name.get_text().strip()
            if not name:
                return
            pending.append((name, provider_check(f'{name} · новий', active=True)))
            provider_name.set_text('')
            update_save()

        add = action(footer, 'Додати', add_draft)
        add.set_sensitive(False)
        provider_name.connect('changed', lambda entry: add.set_sensitive(bool(entry.get_text().strip())))
        provider_name.connect('activate', add_draft)

        def submit():
            name = title.get_text().strip()
            record = replace(service, title=name) if service else CatalogService(identity, name)
            command = CatalogServiceCommand(record, service.revision if service else None)
            selected = tuple(key for key, check in existing.items() if check.get_active())
            if locked_provider_id is not None:
                selected = (locked_provider_id, *selected)
            self.workflows.save_catalog_service_with_providers(
                command,
                selected,
                tuple(name for name, check in pending if check.get_active()),
            )

        save = self._save(editor, 'Зберегти зміни' if service else 'Створити послугу', submit)
        title.connect('changed', update_save)
        update_save()
        editor.window.present()

    def _new_tariff(self, service_id: str | None = None, *, locked_provider_id: str | None = None):
        identity = uuid4().hex
        def changed():
            self._open_tariff(identity)
            self._notify_catalogue_changed()

        editor = self._editor('Новий тариф', changed)
        services = [item for item in self.workflows.list_catalog_services() if not item.archived]
        provider_names = distinct_labels([(item.supplier_id, item.name) for item in self.workflows.list_suppliers()])
        memberships = self.workflows.list_provider_services()
        if locked_provider_id is not None:
            eligible = {item.catalog_service_id for item in memberships
                        if item.provider_id == locked_provider_id and item.active}
            services = [item for item in services if item.catalog_service_id in eligible]
        service_names = distinct_labels([(item.catalog_service_id, item.title) for item in services])
        service = self._choice(editor.box, 'Послуга',
                               [('', 'Оберіть послугу'), *service_names.items()], service_id)
        if locked_provider_id is None:
            provider = self._choice(editor.box, 'Постачальник', [], empty='До послуги ще не додано постачальників.')
        else:
            provider = locked_provider(editor.box, locked_provider_id, provider_names)
        name = editor.entry('name', 'Назва тарифу')
        effective = editor.entry('date', 'Дата застосування (РРРР-ММ-ДД)', self.today().isoformat())
        count = component_count_spinner()
        field_row(editor.box, 'Кількість складових', count)
        component_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        editor.box.append(component_box)
        components = []

        def update_providers(*_args):
            selected = service.get_selected_key()
            if locked_provider_id is not None:
                save.set_sensitive(selected in service_names and locked_provider_id in provider_names)
                return
            choices = [(item.provider_id, provider_names[item.provider_id]) for item in memberships
                       if item.active and item.catalog_service_id == selected and item.provider_id in provider_names]
            rows = choices if len(choices) == 1 else [('', 'Оберіть постачальника'), *choices] if choices else []
            provider.replace_choices(rows, choices[0][0] if len(choices) == 1 else '')
            save.set_sensitive(bool(provider.get_selected_key()))

        def reconcile(*_args):
            while len(components) > count.get_value_as_int():
                row, *_controls = components.pop()
                component_box.remove(row)
            while len(components) < count.get_value_as_int():
                row = section(f'Складова {len(components) + 1}')
                component_box.append(row)
                title = entry_row(row, 'Назва складової')
                kind = self._choice(row, 'Спосіб розрахунку', [
                    ('fixed', 'Фіксована сума'), ('metered', 'За лічильником')])
                measured = section()
                row.append(measured)
                unit = entry_row(measured, 'Одиниця вимірювання')
                role = entry_row(measured, 'Назва регістра')
                resource = self._choice(measured, 'Ресурс лічильника', [
                    ('', 'Оберіть ресурс'), ('electricity', 'Електроенергія'),
                    ('gas', 'Газ'), ('water', 'Вода'), ('custom', 'Інший ресурс'),
                ])
                physical_group = entry_row(measured, 'Група лічильника', '1',
                                           help_text='Однакова група використовує один фізичний лічильник.')
                purpose = entry_row(measured, 'Призначення регістра', 'Основний',
                                    help_text='Вкажіть Основний, День, Ніч або номер зони.')

                price = entry_row(row, 'Ціна', help_text='Залиште поле порожнім, якщо ціну ще не задано.')
                caption = price.get_parent().get_first_child()

                def update_kind(*_args, kind=kind, measured=measured, caption=caption):
                    metered = kind.get_selected_key() == 'metered'
                    measured.set_visible(metered)
                    caption.set_text('Ціна, грн за одиницю' if metered else 'Ціна, грн/місяць')

                kind.connect('notify::selected', update_kind)
                update_kind()
                components.append((row, title, kind, unit, role, resource, physical_group, purpose, price))

        def submit():
            provider_id = provider.get_selected_key()
            catalog_service_id = service.get_selected_key()
            if locked_provider_id is not None and (provider_id != locked_provider_id
                                                  or catalog_service_id not in service_names):
                raise ValueError('Оберіть доступну послугу цього постачальника.')
            if not provider_id or not catalog_service_id:
                raise ValueError('Оберіть послугу та постачальника.')
            tariff_name = name.get_text().strip()
            if not tariff_name:
                raise ValueError('Вкажіть назву тарифу.')
            effective_from = _effective_date(effective.get_text()).isoformat()
            definitions, roles = [], {}
            for number, (_row, title, kind, unit, role, resource, physical_group, purpose, price) in enumerate(components, 1):
                title_text, unit_text, role_text = (field.get_text().strip() for field in (title, unit, role))
                if not title_text:
                    raise ValueError(f'Складова {number}: вкажіть назву.')
                charge_kind = ChargeKind(kind.get_selected_key())
                key = str(number)
                role_key = None
                if charge_kind is ChargeKind.METERED:
                    if not unit_text or not role_text:
                        raise ValueError(f'Складова {number}: вкажіть одиницю вимірювання та назву регістра.')
                    purpose_text = str(purpose.get_text()).strip().casefold()
                    purpose_key = {'основний': 'main', 'день': 'day', 'ніч': 'night'}.get(purpose_text, purpose_text)
                    role_key = physical_role_key(resource.get_selected_key() or '', physical_group.get_text(), purpose_key)
                    existing = roles.get(role_key)
                    if existing is not None and existing.unit != unit_text:
                        raise ValueError('Один регістр повинен мати однакову одиницю вимірювання.')
                    roles.setdefault(role_key, TariffMeasurementRole(role_key, role_text, unit_text))
                price_text = price.get_text().strip()
                rate = TariffRateDefinition(effective_from, _price(price_text) if price_text else None)
                definitions.append(TariffComponentDefinition(key, title_text, charge_kind,
                                   unit_text if role_key else '', role_key, (rate,)))
            plan = ServiceTariffPlan(identity, provider_id, catalog_service_id,
                                     tariff_name, tuple(definitions), tuple(roles.values()))
            meter_groups(plan)
            self.workflows.create_service_tariff_plan(plan)

        save = self._save(editor, 'Створити тариф', submit)
        if locked_provider_id is None:
            provider.connect('notify::selected',
                             lambda choice, _param: save.set_sensitive(bool(choice.get_selected_key())))
        service.connect('notify::selected', update_providers)
        update_providers()
        count.connect('value-changed', reconcile)
        reconcile()
        editor.window.present()

    def _edit_prices(self, plan_id: str):
        retained = self.workflows.plan_form(plan_id)
        editor = self._editor('Змінити тариф', self.refresh)
        effective = editor.entry('date', 'Дата застосування (РРРР-ММ-ДД)', self.today().isoformat())
        fields = {}
        edited = set()
        updating = False

        def value_at(component, day):
            rate = _rate_at(component, day)
            return rate.value if rate else None

        def mark_edited(_entry, key):
            if not updating:
                edited.add(key)

        def sync(*_args):
            nonlocal updating
            try:
                day = _effective_date(effective.get_text())
            except ValueError:
                return
            updating = True
            try:
                for component in retained.plan.components:
                    if component.key not in edited:
                        fields[component.key].set_text(_price_text(value_at(component, day)))
            finally:
                updating = False

        for component in retained.plan.components:
            entry = editor.entry(component.key, f'{component.title}, грн/{component.unit or "місяць"}')
            fields[component.key] = entry
            entry.connect('changed', mark_edited, component.key)
        effective.connect('changed', sync)
        sync()

        def submit():
            day = _effective_date(effective.get_text())
            changes = []
            for component in retained.plan.components:
                if component.key in edited:
                    entered = fields[component.key].get_text().strip()
                    amount = _price(entered) if entered else None
                    if amount != value_at(component, day):
                        changes.append(SharedRateEdit(component.key, day.isoformat(), amount))
            if changes:
                preview = self.workflows.preview_plan(retained, tuple(changes))
                self.workflows.confirm_plan(preview, False)

        self._save(editor, 'Зберегти зміни', submit)
        editor.window.present()
