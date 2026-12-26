"""Connection of a catalogue service and its transfer to another provider."""
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import timedelta

from application.desktop.household_workflow import kyiv_clock
from application.desktop.interfaces import DesktopWorkflows
from application.household_storage import (
    ServiceChange,
    ServiceConfigurationPreparation,
    ServiceSetup,
)
from core.catalog import ChargeKind
from core.households import (
    HouseholdContext,
    HouseholdError,
    HouseholdService,
    MeasurementBinding,
    MeterCapability,
    MeterGroup,
    PhysicalMeter,
    has_distinct_meter_choices,
    meter_group_options,
    physical_binding_operation,
    physical_meter,
    validate_month,
)
from core.service_catalogue import ServiceTariffPlan
from presentation.command_errors import command_error_message
from presentation.household_display import distinct_labels
from presentation.views import Page

from .account_labels import account_labels
from .meter_labels import meter_title
from .meters import new_meter_editor
from .readings import EndpointKey, endpoint_fields, endpoint_readings, physical_date
from .service_changes import OpenEditor, require_service, resolve_captured

BILLING_METHODS = (
    ('metered', 'За показниками'), ('fixed', 'Фіксований тариф'), ('monthly_amount', 'Щомісячна сума від постачальника'),
)
INVALID_MONTH = 'Вкажіть дійсний місяць у форматі РРРР-ММ.'

# Installed meters that measure a group together, and what each of them supplies.
MeterOptions = dict[tuple[str, ...], tuple[tuple[MeterCapability, ...], ...]]


class ServiceConnectionForm:
    """One form for a new service and for the transfer of a connected one.

    The offered providers, tariffs and meters follow the typed month. What the user chose is kept
    in a draft, so a month without that offer does not lose it.
    """

    def __init__(
        self, workflows: DesktopWorkflows, view: Page, open_editor: OpenEditor, context: HouseholdContext,
        service: HouseholdService | None = None, month: str | None = None, *,
        on_transfer: Callable[[str], None],
    ):
        if service is not None:
            require_service(workflows, context, service)
        self.workflows = workflows
        self.view = view
        self.context = context
        self.service = service
        self._open_editor = open_editor
        self._on_transfer = on_transfer
        self._load_catalogue()
        self.editor = open_editor(
            'Підключення послуги з каталогу' if service is None else 'Змінити постачальника', dismiss='Скасувати',
        )

        self._draft: dict[str, str | None] = {}
        self._draft_sources: dict[tuple[str, str], tuple[str, ...]] = {}
        self._submission_edited = False
        # What the form currently offers.
        self._month: str | None = None
        self._offered_for: str | None = None
        self._offered_providers: tuple[tuple[str, str], ...] = ()
        self._intended_provider: str | None = None
        self._compatible_plans: dict[str, ServiceTariffPlan] = {}
        self._retained: tuple[MeasurementBinding, ...] = ()
        self._current_metered = False
        self._sources: dict[tuple[str, str], tuple[MeterGroup, MeterOptions]] = {}
        self._missing_meters = ''
        self._can_install = False
        self._can_date_switch = False

        self._build(month)
        self._refresh_offers()
        self._update_submit()

    def _load_catalogue(self) -> None:
        workflows = self.workflows
        self._catalog = workflows.list_catalog_services()
        self._service_names = distinct_labels([
            (item.catalog_service_id, item.title) for item in self._catalog if not item.archived
        ])
        suppliers = workflows.list_suppliers()
        self._provider_names = distinct_labels([(p.supplier_id, p.name) for p in suppliers])
        self._active_providers = {p.supplier_id for p in suppliers if not p.archived}
        self._plans = workflows.list_service_tariff_plans()
        self._accounts = workflows.list_accounts()
        self._supplier_accounts = workflows.list_supplier_accounts()

    # Fields

    def _build(self, month: str | None) -> None:
        editor = self.editor
        body = editor.body
        self._incumbent = None
        if self.service is None:
            editor.choice('service', 'Послуга', self._service_names.items())
        else:
            household = next(home.name for home in self.workflows.list_households()
                             if home.household_id == self.context.household_id)
            catalogued = next(item.title for item in self._catalog
                              if item.catalog_service_id == self.service.catalog_service_id)
            body.add_text(f'Оселя: {household}')
            body.add_text(f'Послуга з каталогу: {catalogued}')
            body.add_text(f'Підключення: {self.service.title}')
            self._incumbent = body.add_text('')
        editor.choice('provider', 'Постачальник', [])
        editor.choice('method', 'Спосіб нарахування', BILLING_METHODS)
        self._plan_row = body.add_section()
        editor.choice('plan', 'Тариф', [], area=self._plan_row)
        editor.entry('month', 'Перший місяць РРРР-ММ', month or kyiv_clock().strftime('%Y-%m'))
        self._switch_day = None
        if self.service is not None:
            self._switch_day = body.add_section()
            editor.entry('switch_date', 'Дата зміни РРРР-ММ-ДД (необов’язково)', area=self._switch_day)
            self._switch_day.set_visible(False)
        self._month_problem = body.add_notice(tone='danger')
        editor.choice('account', 'Рахунок оплати', [])
        submissions = distinct_labels([
            (account.supplier_account_id, f'{self._provider_names[account.supplier_id]} · {account.account_number}')
            for account in self._supplier_accounts
        ])
        editor.choice('submission', 'Особовий рахунок для подання показників',
                      [('', 'Не задано'), *submissions.items()], '')

        self._source_section = editor.add_section('Джерела показників')
        self._source_rows = self._source_section.add_section()
        self._source_problem = self._source_section.add_notice()
        self._install = self._source_section.add_command('Встановити лічильник', self._install_meter)
        self._submit = editor.action(
            'Підключити' if self.service is None else 'Зберегти зміну постачальника',
            self._save, close=False, role='primary',
        )
        if self.service is None:
            editor.watch('service', self._service_changed)
        for key, changed in (
            ('month', self._refresh_offers), ('provider', self._provider_changed), ('method', self._method_changed),
            ('plan', self._plan_changed), ('account', self._account_changed),
            ('submission', self._submission_changed),
        ):
            editor.watch(key, changed)

    @property
    def _catalog_service_id(self) -> str | None:
        return self.editor.selected('service') if self.service is None else self.service.catalog_service_id

    @property
    def _is_current(self) -> bool:
        return self.context == self.workflows.context

    def _install_meter(self) -> None:
        if not self._is_current:
            self._update_submit()
            return
        new_meter_editor(
            self.workflows,
            lambda title: self.view.new_editor(title, self._refresh_sources, over=self.editor),
            self.context, month=self.editor.text('month').strip(), catalog_service_id=self._catalog_service_id,
        ).present()

    # Draft of the user's choices

    def _discard_draft(self, *keys: str) -> None:
        for key in keys:
            self._draft.pop(key, None)
        self._draft_sources.clear()

    def _keep_provider(self, *, allow_prompt: bool = False) -> bool:
        """Start a new draft for another provider; False when the choice is not the user's."""
        selected = self.editor.selected('provider')
        if self._offered_for != self._catalog_service_id:
            return False
        if not selected and not (allow_prompt and self.service is not None and selected == ''):
            return False
        if self._intended_provider != selected:
            self._discard_draft('account', 'plan')
            self._intended_provider = selected
        return True

    def _service_changed(self) -> None:
        self._offered_for = None
        self._intended_provider = None
        self._submission_edited = False
        self.editor.select('submission', '')
        self._discard_draft('account', 'plan')
        self._refresh_offers()

    def _provider_changed(self) -> None:
        if self._keep_provider(allow_prompt=True):
            self._refresh_provider()

    def _method_changed(self) -> None:
        self._keep_provider()
        self._discard_draft('plan')
        self._refresh_plans()

    def _plan_changed(self) -> None:
        if self._keep_provider():
            self._draft_sources.clear()
            self._draft['plan'] = self.editor.selected('plan')
            self._refresh_sources()

    def _account_changed(self) -> None:
        if self._keep_provider():
            self._draft['account'] = self.editor.selected('account')
        self._update_submit()

    def _submission_changed(self) -> None:
        self._submission_edited = True

    def _source_changed(self, plan_id: str, key: tuple[str, str]) -> None:
        if self._keep_provider():
            if self._draft.get('plan') != plan_id:
                self._draft_sources.clear()
                self._draft['plan'] = plan_id
            self._draft_sources[plan_id, key[1]] = self.editor.selected(key)
        self._update_submit()

    # Offers of the typed month

    def _refresh_offers(self) -> None:
        editor = self.editor
        month = editor.text('month').strip()
        service_id = self._catalog_service_id
        self._month = None
        try:
            validate_month(month)
        except ValueError:
            self._month_problem.set_text(INVALID_MONTH)
            self._refresh_sources()
            return
        self._month_problem.set_text('')
        if not self._is_current:
            self._update_submit()
            return
        current_provider = None
        if self.service is not None:
            assert self._incumbent is not None
            try:
                current = resolve_captured(self.workflows, self.context, self.service, month)
            except ValueError:
                self._incumbent.set_text('')
                self._refresh_sources()
                return
            self._current_metered = current.assignment.billing_method == 'metered'
            current_provider = current.assignment.provider_id
            self._incumbent.set_text(
                f'Чинний постачальник: {self._provider_names.get(current_provider or "", "—")}')
            self._retained = current.measurement_bindings or ()
            if not self._submission_edited:
                editor.select('submission', current.assignment.submission_supplier_account_id or '')
        available = self.workflows.list_available_provider_services(service_id, month) if service_id else ()
        self._month = month
        eligible = {item.provider_id for item in available if item.provider_id != current_provider}
        offered = tuple((key, caption) for key, caption in self._provider_names.items()
                        if key in eligible and key in self._active_providers)
        service_changed = self._offered_for != service_id
        previous = editor.selected('provider')
        if service_changed or offered != self._offered_providers:
            prompt = (('', 'Оберіть нового постачальника'),) if self.service is not None and offered else ()
            editor.replace_choices('provider', (*prompt, *offered), self._intended_provider or '')
            self._offered_for, self._offered_providers = service_id, offered
        if self.service is None and self._intended_provider is None and offered:
            self._intended_provider = editor.selected('provider')
        if service_changed or previous != editor.selected('provider'):
            self._refresh_provider()
        else:
            self._refresh_sources()

    def _refresh_provider(self) -> None:
        numbers = {account.supplier_account_id: account.account_number for account in self._supplier_accounts
                   if account.supplier_id == self.editor.selected('provider')}
        self.editor.replace_choices('account', distinct_labels([
            (account.account_id, f'{account.title} · {numbers[account.supplier_account_id]}')
            for account in self._accounts if account.supplier_account_id in numbers
        ]).items(), self._draft.get('account', ''))
        self._refresh_plans()

    def _refresh_plans(self) -> None:
        provider_id = self.editor.selected('provider')
        method = self.editor.selected('method')
        self._compatible_plans = {
            plan.plan_id: plan for plan in self._plans
            if (plan.provider_id, plan.catalog_service_id) == (provider_id, self._catalog_service_id)
            and _charges_by(plan, method)
        }
        self.editor.replace_choices(
            'plan', distinct_labels([(plan.plan_id, plan.name) for plan in self._compatible_plans.values()]).items(),
            self._draft.get('plan', ''),
        )
        self._plan_row.set_visible(method != 'monthly_amount')
        self._refresh_sources()

    def _refresh_sources(self) -> None:
        editor = self.editor
        for key in self._sources:
            editor.take(key)
        self._sources = {}
        self._source_rows.clear()
        self._missing_meters = ''
        self._can_install = False
        plan = self._compatible_plans.get(editor.selected('plan'))
        if plan is not None and editor.selected('method') == 'metered' and self._month:
            if not self._is_current:
                self._update_submit()
                return
            self._offer_meters(plan, self._month)
        self._source_section.set_visible(bool(self._sources) or bool(self._missing_meters))
        self._update_submit()

    def _offer_meters(self, plan: ServiceTariffPlan, month: str) -> None:
        installations = self.workflows.meter_installations(self.context)
        captions = {item.installation_id: meter_title(item) for item in installations}
        meters: list[PhysicalMeter] = []
        for item in installations:
            first = next(episode for episode in item.snapshot.episodes
                         if episode.episode_id == item.episode_ids[0])
            assert self.context.household_id is not None
            meter = physical_meter(item.installation_id, item.catalog_service_id, item.installed,
                                   first.opening.month, item.snapshot, self.context.household_id, month)
            if meter is not None and item.catalog_service_id is not None:
                meters.append(replace(meter, channels=tuple(
                    (number, replace(source, unit='—')) for number, source in meter.channels
                )))
        try:
            groups = meter_group_options(plan, tuple(meters), self._retained)
        except HouseholdError as error:
            self._missing_meters = command_error_message(error)
            return
        unmet = [group for group, options in groups if not options]
        if unmet:
            self._can_install = True
            self._missing_meters = self._describe_missing(plan, unmet)
        elif not has_distinct_meter_choices(tuple(tuple(options) for _, options in groups)):
            self._can_install = True
            self._missing_meters = 'Для цього тарифу потрібні окремі лічильники для різних груп.'
        for position, (group, options) in enumerate(groups, 1):
            if not options:
                continue
            key = ('source', group.identity)
            names = distinct_labels([
                (members, ('Сума: ' if len(members) > 1 else '') + ' + '.join(captions[member] for member in members))
                for members in options
            ])
            caption = 'Лічильник' if len(groups) == 1 else f'Лічильник · група {group.identity or position}'
            self.editor.choice(key, caption, [('', 'Оберіть лічильник'), *names.items()],
                               self._draft_sources.get((plan.plan_id, group.identity), ''), area=self._source_rows)
            self.editor.watch(key, lambda key=key: self._source_changed(plan.plan_id, key))
            self._sources[key] = group, options

    def _describe_missing(self, plan: ServiceTariffPlan, groups: Iterable[MeterGroup]) -> str:
        roles = {role.role_key: role for role in plan.measurement_roles}
        requirements = []
        for group in groups:
            registers = dict.fromkeys(
                f'{roles[key].title} ({roles[key].unit})'
                for _, key, _, _ in sorted(group.components, key=lambda component: int(component[2]))
            )
            requirements.append(f'{self._service_names[group.resource]} · {", ".join(registers)}')
        return ('Немає сумісних встановлених лічильників для цього тарифу. '
                'Потрібні регістри: ' + '; '.join(requirements) + '.')

    def _update_submit(self) -> None:
        editor = self.editor
        method = editor.selected('method')
        self._can_date_switch = self._month is not None and self._current_metered and method == 'metered'
        if self._switch_day is not None:
            self._switch_day.set_visible(self._can_date_switch)
        chosen = [editor.selected(key) or () for key in self._sources]
        members = [member for identities in chosen for member in identities]
        problem = self._missing_meters or (
            'Оберіть різні лічильники для різних груп.' if len(members) != len(set(members)) else '')
        self._source_problem.set_text(problem)
        self._install.set_visible(self._can_install)
        self._submit.set_enabled(
            self._month is not None and self._is_current and bool(editor.selected('provider'))
            and bool(editor.selected('account')) and (method == 'monthly_amount' or bool(editor.selected('plan')))
            and not problem and all(chosen)
        )

    # Submission

    def _save(self) -> None:
        editor, service = self.editor, self.service
        if service is not None and not editor.is_open:
            return
        month = editor.text('month').strip()
        validate_month(month)
        if service is None:
            self.workflows.validate_context(self.context)
            provider_id = editor.key('provider')
        else:
            current = resolve_captured(self.workflows, self.context, service, month)
            provider_id = editor.key('provider')
            if self._month != month or not provider_id or provider_id == current.assignment.provider_id:
                raise ValueError('Оберіть іншого постачальника для вказаного місяця.')
        prepared = self.workflows.prepare_service(self._command(provider_id, month))
        if service is not None:
            if prepared.service_revision != service.revision:
                raise ValueError('Послуга змінилася. Відкрийте форму знову.')
            if prepared.handoff is not None:
                self._confirm_handoff(service, prepared)
                return
        self.workflows.commit_service(prepared)
        editor.on_success()
        editor.close()

    def _command(self, provider_id: str, month: str) -> ServiceSetup | ServiceChange:
        editor, service = self.editor, self.service
        assert self.context.household_id is not None
        bindings = []
        for key, (group, options) in self._sources.items():
            selected = editor.key(key)
            if selected not in options:
                raise ValueError('Оберіть сумісний встановлений лічильник.')
            for (component, role, _, _), sources in zip(group.components, options[selected], strict=True):
                bindings.append(MeasurementBinding(
                    'new' if service is None else service.service_id, component, role, month, sources,
                    physical_binding_operation(sources, self._retained),
                ))
        method = editor.key('method')
        account_id = editor.key('account')
        plan_id = None if method == 'monthly_amount' else editor.key('plan')
        submission_id = editor.key('submission') or None
        if service is None:
            return ServiceSetup(
                self.context.household_id, provider_id, account_id, method, month, editor.key('service'),
                plan_id=plan_id, submission_supplier_account_id=submission_id, bindings=tuple(bindings),
                installation_context=self.context,
            )
        return ServiceChange(
            self.context.household_id, service.service_id, provider_id, account_id, method, month,
            plan_id=plan_id, submission_supplier_account_id=submission_id, bindings=tuple(bindings),
            installation_context=self.context,
            switch_date=physical_date(editor, 'switch_date') if self._can_date_switch else None,
        )

    def _confirm_handoff(self, service: HouseholdService, prepared: ServiceConfigurationPreparation) -> None:
        """Collect the readings both providers use on the day of the transfer."""
        handoff = prepared.handoff
        assert handoff is not None
        day = handoff.closure_date
        captions = account_labels(self.workflows, self._accounts)
        old_account = handoff.services[0][1]
        editor = self._open_editor('Передача показників новому постачальнику', dismiss='Назад', over=self.editor)
        editor.body.add_text(f'До {day - timedelta(days=1):%Y-%m-%d} включно · {captions[old_account]}')
        editor.body.add_text(f'З {day:%Y-%m-%d} · {captions[prepared.command.account_id]}')
        keys: tuple[EndpointKey, ...] = ()
        if handoff.actionable:
            readings = editor.add_section('Показники на дату зміни')
            keys = endpoint_fields(editor, readings, self.workflows, self.context, handoff, {})
            if not keys:
                readings.add_text('Усі потрібні показники вже збережені.')
        else:
            editor.body.add_text('Показники можна буде внести з дати зміни постачальника.')

        def submit() -> None:
            if not self.editor.is_open:
                raise ValueError('Відкрийте форму зміни постачальника знову.')
            require_service(self.workflows, self.context, service)
            successor = self.workflows.commit_service(prepared, readings=endpoint_readings(editor, keys))
            self._on_transfer(successor.service_id if handoff.actionable else service.service_id)
            self.editor.close()

        editor.action('Підтвердити передачу' if handoff.actionable else 'Запланувати зміну', submit)
        editor.present()


def _charges_by(plan: ServiceTariffPlan, method: str) -> bool:
    kinds = {component.kind for component in plan.components}
    return ChargeKind.METERED in kinds if method == 'metered' else method == 'fixed' and kinds == {ChargeKind.FIXED}
