"""Household service configuration."""
# pyright: reportMissingImports=false
from dataclasses import replace
from datetime import date
from decimal import Decimal

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.household_workflow import kyiv_clock
from application.desktop.metering_contract import HouseholdMeteringScreen
from application.household_storage import (
    ServiceChange,
    ServiceSetup,
)
from core.catalog import ChargeKind
from core.households import (
    HouseholdError,
    MeasurementBinding,
    MeterCapability,
    validate_month,
)
from core.metering import ChannelValue, MeasurementChannel
from core.period_workflow import NamedValue
from core.service_presets import BUILT_IN_PRESETS
from gtk_ui.controls import KeyDropDown, OverflowMenu, label
from gtk_ui.form_style import (
    card_header,
    choice_row,
    content_card,
    section,
)
from presentation.household_display import (
    distinct_labels,
)

from .meter_labels import meter_captions
from .page import HouseholdPage, has_selected_household


class GtkHouseholdServices(HouseholdPage):
    def __init__(self, workflows, on_success, *, allow_presets=True):
        super().__init__(workflows, on_success)
        self.allow_presets = allow_presets

    def refresh(self):
        self.start('Послуги оселі')
        if not has_selected_household(self.workflows):
            self.content.append(label('Оберіть оселю'))
            return
        context = self.workflows.context
        services = self.workflows.list_services()
        self.add('catalogue' if self.allow_presets else 'new', 'Додати послугу', self.connect_catalogue,
                 style='btn-primary')
        if self.allow_presets:
            self.add('new', 'Додати послугу за шаблоном', self.new)
        if not services:
            self.content.append(label('Підключень немає. Спільні послуги налаштовуються в розділі «Послуги й тарифи».'))
            return
        month = kyiv_clock().strftime('%Y-%m')
        plans = {plan.plan_id: plan.name for plan in self.workflows.list_plans()}
        providers = distinct_labels([(provider.supplier_id, provider.name) for provider in self.workflows.list_suppliers()])
        presets = {(preset.key, preset.version) for preset in BUILT_IN_PRESETS.all()}
        for service in services:
            card = content_card()
            menu = OverflowMenu(card=True)
            header = card_header(service.title)
            header.append(menu)
            card.append(header)
            self.box.append(card)
            assignments, _ = self.workflows.service_histories(service.service_id)
            current = max((row for row in assignments if row.effective_month <= month),
                          key=lambda row: row.effective_month, default=None)
            if current is None:
                card.append(label('На поточний місяць послугу не налаштовано'))
            else:
                provider = providers.get(current.provider_id or '')
                if provider:
                    card.append(label(provider))
                if current.billing_method == 'monthly_amount':
                    card.append(label('Щомісячна сума від постачальника'))
                else:
                    tariff = plans.get(current.plan_id or '', 'не задано')
                    card.append(label(f'Тариф: {tariff}'))
            preset_service = (self.allow_presets and service.catalog_service_id is None
                              and (service.preset_key, service.preset_version) in presets)
            canonical = service.catalog_service_id is not None
            if canonical:
                self.add((service.service_id, 'switch'), 'Змінити постачальника',
                         lambda s=service: self._catalogue_editor(context, s), menu=menu)
                self.add((service.service_id, 'cease'), 'Припинити послугу',
                         lambda s=service: self._cease(context, s), style='btn-danger', menu=menu)
            for action, caption, callback in (
                ('assignment', 'Рахунок і план з місяця', self.assignment),
                ('disable', 'Останній активний місяць', self.disable),
                ('resume', 'Відновити з місяця', self.resume),
                ('defaults', 'Типові обсяги', self.defaults),
                ('history', 'Історія призначень', self.history),
            ):
                if action in ('assignment', 'defaults') and not preset_service:
                    continue
                if action == 'disable' and canonical:
                    continue
                self.add((service.service_id, action), caption, lambda s=service, c=callback: c(s.service_id), menu=menu)

    def _require_service(self, context, captured):
        self.workflows.validate_context(context)
        if captured not in self.workflows.list_services():
            raise ValueError('Послуга змінилася. Оновіть список і відкрийте форму знову.')

    def _resolve_captured(self, context, captured, month):
        self._require_service(context, captured)
        try:
            resolved = self.workflows.resolve_service(captured.service_id, month)
        except HouseholdError as error:
            raise ValueError(self._lifecycle_message(error)) from error
        if resolved.service != captured:
            raise ValueError('Послуга змінилася. Оновіть список і відкрийте форму знову.')
        return resolved

    def open_provider_followup(self, context, notice: ProviderAvailabilityNotice, *, switch: bool):
        self.workflows.validate_context(context)
        if context is None or context.household_id != notice.household_id:
            raise ValueError('Робочий простір змінився. Відкрийте дію знову.')
        service = next((row for row in self.workflows.list_services()
                        if row.service_id == notice.service_id and row.revision == notice.service_revision), None)
        month = notice.switch_month if switch else notice.cessation_month
        current = next((item for item in self.workflows.provider_availability_notices(notice.household_id)
                        if item.service_id == notice.service_id and item.provider_id == notice.provider_id), None)
        current_month = (current.switch_month if switch else current.cessation_month) if current else None
        if service is None or month is None or current is None or current.cutoff_month != notice.cutoff_month or current_month != month:
            raise ValueError('Послуга або її доступність змінилася. Оновіть огляд оселі.')
        if switch:
            editor = self._catalogue_editor(context, service, month)
        else:
            editor = self._cease(context, service, month)
        editor.window.present()

    @staticmethod
    def _lifecycle_message(error):
        message = str(error)
        if message == 'Expected a valid calendar month YYYY-MM':
            return 'Вкажіть дійсний календарний місяць у форматі РРРР-ММ.'
        if message == 'No configuration at requested month':
            return 'На вказаний місяць послугу ще не налаштовано. Оберіть інший місяць.'
        if message == 'Month precedes migration cutover':
            return 'Вказаний місяць передує перенесенню даних оселі. Оберіть інший місяць.'
        if message.startswith('Change interrupts recorded meter history'):
            return 'Ця зміна перериває збережену історію лічильника. Оберіть інший місяць.'
        if message.startswith('Cannot submit the final meter period'):
            return 'Останній період лічильника вже недоступний для подання. Оберіть інший місяць.'
        if message.startswith('No eligible meter opening'):
            return 'Для цього джерела неможливо додати початкові показники. Оберіть інше джерело або місяць.'
        if message in ('Activity would change a saved charge', 'Configuration change affects saved month',
                       'Assignment would change a saved charge', 'Resumption affects saved charges'):
            return 'Ця зміна зачіпає збережені нарахування. Оберіть інший місяць.'
        if message == 'New service affects saved household months':
            return 'Ця зміна зачіпає збережений період оселі. Оберіть інший місяць.'
        if message.startswith('Provider service is unavailable from '):
            return f'Пропозиція постачальника недоступна з {message.rsplit(" ", 1)[-1]}. Оберіть іншого постачальника.'
        return message

    def _cease(self, context, captured, initial_month=''):
        self._require_service(context, captured)
        editor = self.editor('Припинити послугу')
        editor.box.append(label(captured.title))
        month = editor.entry('month', 'Перший неактивний місяць РРРР-ММ', initial_month)
        summary = label('')
        editor.box.append(summary)
        approved = None

        def invalidate(*_args):
            nonlocal approved
            approved = None
            summary.set_text('')
            confirm.set_sensitive(False)

        def preview():
            nonlocal approved
            invalidate()
            cutoff = month.get_text().strip()
            self._resolve_captured(context, captured, cutoff)
            form = self.workflows.activity_form(captured.service_id, cutoff, active=False)
            if form.context != context or form.expected_revision != captured.revision:
                raise ValueError('Послуга змінилася. Відкрийте форму знову.')
            _, activity = self.workflows.service_histories(captured.service_id)
            resume = min((item.effective_month for item in activity
                          if item.active and item.effective_month > cutoff), default=None)
            self._require_service(context, captured)
            text = f'«{captured.title}» неактивна з {cutoff}.'
            if resume is not None:
                text += f' Заплановане відновлення з {resume} збережеться.'
            summary.set_text(text)
            approved = form
            confirm.set_sensitive(True)

        def submit():
            if not editor.window.get_visible():
                return
            self._require_service(context, captured)
            if approved is None or approved.effective_month != month.get_text().strip():
                raise ValueError('Перевірте перший неактивний місяць і підтвердьте його.')
            try:
                self.workflows.submit_activity(approved)
            except HouseholdError as error:
                raise ValueError(self._lifecycle_message(error)) from error

        editor.action('Перевірити', preview, close=False)
        confirm = editor.action('Підтвердити припинення', submit, style='btn-danger')
        confirm.set_sensitive(False)
        month.connect('changed', invalidate)
        return editor

    def connect_catalogue(self):
        return self._catalogue_editor(self.workflows.context)

    def _catalogue_editor(self, context, captured=None, initial_month=None):
        assert context is not None and context.household_id is not None
        if captured is not None:
            self._require_service(context, captured)
        editor = self.editor('Підключення послуги з каталогу' if captured is None else 'Змінити постачальника')
        catalog = self.workflows.list_catalog_services()
        services = distinct_labels([(s.catalog_service_id, s.title) for s in catalog if not s.archived])
        suppliers = self.workflows.list_suppliers()
        provider_names = distinct_labels([(p.supplier_id, p.name) for p in suppliers])
        active_providers = {p.supplier_id for p in suppliers if not p.archived}
        plans = self.workflows.list_service_tariff_plans()
        accounts = self.workflows.list_accounts()
        personal_accounts = self.workflows.list_supplier_accounts()
        screen = self.workflows.metering_screen()
        assert isinstance(screen, HouseholdMeteringScreen)
        stream_labels, register_labels = meter_captions(screen)

        service = None
        incumbent = None
        if captured is None:
            service = editor.choice('service', 'Послуга', list(services.items()))
        else:
            household_name = next(h.name for h in self.workflows.list_households()
                                  if h.household_id == context.household_id)
            catalogue_name = next(s.title for s in catalog if s.catalog_service_id == captured.catalog_service_id)
            editor.box.append(label(f'Оселя: {household_name}'))
            editor.box.append(label(f'Послуга з каталогу: {catalogue_name}'))
            editor.box.append(label(f'Підключення: {captured.title}'))
            incumbent = label('')
            editor.box.append(incumbent)

        def catalogue_id():
            if captured is not None:
                return captured.catalog_service_id
            assert service is not None
            return service.get_selected_key()

        provider = editor.choice('provider', 'Постачальник', [])
        method = editor.choice('method', 'Спосіб нарахування', [
            ('metered', 'За показниками'), ('fixed', 'Фіксований тариф'),
            ('monthly_amount', 'Щомісячна сума від постачальника'),
        ])
        plan_row = section()
        editor.box.append(plan_row)
        plan = editor.choice('plan', 'Тариф', [], group=plan_row)
        month_entry = editor.entry('month', 'Перший місяць РРРР-ММ', initial_month or date.today().strftime('%Y-%m'))
        account = editor.choice('account', 'Рахунок оплати', [])
        submission_labels = distinct_labels([
            (a.supplier_account_id, f'{provider_names[a.supplier_id]} · {a.account_number}')
            for a in personal_accounts
        ])
        submission = editor.choice('submission', 'Особовий рахунок для подання показників',
                                   [('', 'Не задано'), *submission_labels.items()])
        sources = editor.page.add_section('Джерела показників')
        editor.page.body.reorder_child_after(editor.actions, sources)
        source_rows = section()
        sources.append(source_rows)
        source_fields = {}
        compatible_plans = {}
        updating = False
        draft_choices = {}
        draft_sources = {}
        submission_edited = False
        retained = ()
        draft_month = None
        projected_catalogue_id = None
        intended_provider = None
        provider_options = ()
        provider_dependents = ('account', 'plan')

        def discard_draft(dependents):
            for dependent in dependents:
                draft_choices.pop(dependent, None)
            draft_sources.clear()

        def retain_provider(*, allow_prompt=False):
            nonlocal intended_provider
            selected = provider.get_selected_key()
            if projected_catalogue_id != catalogue_id():
                return False
            if not selected and not (allow_prompt and captured is not None and selected == ''):
                return False
            if intended_provider != selected:
                discard_draft(provider_dependents)
                intended_provider = selected
            return True

        def remember_choice(control, _property, key):
            if not updating and retain_provider():
                draft_choices[key] = control.get_selected_key()

        def submission_changed(*_args):
            nonlocal submission_edited
            if not updating:
                submission_edited = True

        def remember_source(control, _property, key):
            if not updating and retain_provider():
                plan_id, _component_key = key
                if draft_choices.get('plan') != plan_id:
                    draft_sources.clear()
                    draft_choices['plan'] = plan_id
                draft_sources[key] = control.get_selected_key()

        def refresh_sources():
            nonlocal source_rows
            sources.remove(source_rows)
            source_rows = section()
            sources.append(source_rows)
            for key in source_fields:
                del editor.choices[key]
            source_fields.clear()
            tariff = compatible_plans.get(plan.get_selected_key())
            if tariff is not None:
                roles = {role.role_key: role for role in tariff.measurement_roles}
                for component in tariff.components:
                    if component.kind is not ChargeKind.METERED:
                        continue
                    role = roles[component.channel_key]
                    key = ('source', component.key)
                    if captured is None:
                        registers = [
                            ((snapshot.stream.stream_id, register.channel_id),
                             f'{stream_labels[snapshot.stream.stream_id]} · {register_labels[snapshot.stream.stream_id][register.channel_id]}')
                            for snapshot in screen.streams for register in snapshot.stream.channels
                            if register.unit == role.unit
                        ]
                    else:
                        def caption(source):
                            return f'{stream_labels[source.stream_id]} · {register_labels[source.stream_id][source.channel_id]}'

                        registers: list[tuple[tuple[str, tuple[MeterCapability, ...]], str]] = [
                            (('single', (source,)), caption(source))
                            for snapshot in screen.streams for register in snapshot.stream.channels
                            if register.unit == role.unit
                            for source in (MeterCapability(snapshot.stream.stream_id, register.channel_id, register.unit),)
                        ]
                        sums = dict.fromkeys(tuple(binding.sources) for binding in retained
                                             if binding.operation == 'SUM'
                                             and all(source.unit == role.unit for source in binding.sources))
                        registers.extend((('SUM', members), 'Сума: ' + ' + '.join(map(caption, members)))
                                         for members in sums)
                    control = KeyDropDown()
                    prompt = 'Оберіть регістр' if captured is None else 'Оберіть джерело'
                    draft_key = (tariff.plan_id, component.key)
                    control.replace_choices([('', prompt), *registers] if registers else [],
                                            draft_sources.get(draft_key, ''))
                    control.connect('notify::selected', remember_source, draft_key)
                    choice_row(source_rows, f'{component.title} ({role.unit})', control,
                               'Створіть лічильник з відповідною одиницею в розділі «Лічильники»')
                    editor.choices[key] = control
                    source_fields[key] = role
            sources.set_visible(bool(source_fields))

        def refresh_plan():
            provider_id = provider.get_selected_key()
            billing_method = method.get_selected_key()
            compatible_plans.clear()
            if billing_method != 'monthly_amount':
                for tariff in plans:
                    if (tariff.provider_id, tariff.catalog_service_id) != (provider_id, catalogue_id()):
                        continue
                    kinds = {component.kind for component in tariff.components}
                    if (billing_method == 'metered' and ChargeKind.METERED in kinds
                            or billing_method == 'fixed' and kinds == {ChargeKind.FIXED}):
                        compatible_plans[tariff.plan_id] = tariff
            plan.replace_choices(distinct_labels([(t.plan_id, t.name) for t in compatible_plans.values()]).items(),
                                 draft_choices.get('plan', ''))
            plan_row.set_visible(billing_method != 'monthly_amount')
            refresh_sources()

        def refresh_provider():
            personal = {a.supplier_account_id: a.account_number for a in personal_accounts
                        if a.supplier_id == provider.get_selected_key()}
            account.replace_choices(distinct_labels([
                (a.account_id, f'{a.title} · {personal[a.supplier_account_id]}')
                for a in accounts if a.supplier_account_id in personal
            ]).items(), draft_choices.get('account', ''))
            refresh_plan()

        def refresh_service():
            nonlocal retained, draft_month, projected_catalogue_id, provider_options, intended_provider
            month = editor.text('month').strip()
            service_id = catalogue_id()
            draft_month = None
            try:
                validate_month(month)
            except ValueError:
                return
            current_provider = None
            old_sources = retained
            if captured is not None:
                assert incumbent is not None
                try:
                    current = self._resolve_captured(context, captured, month)
                except ValueError:
                    incumbent.set_text('')
                    return
                current_provider = current.assignment.provider_id
                incumbent.set_text(f'Чинний постачальник: {provider_names.get(current_provider or "", "—")}')
                retained = current.measurement_bindings or ()
                if not submission_edited:
                    submission.set_selected_key(current.assignment.submission_supplier_account_id or '')
            available = self.workflows.list_available_provider_services(service_id, month) if service_id else ()
            draft_month = month
            eligible = {m.provider_id for m in available if m.provider_id != current_provider}
            options = tuple((key, caption) for key, caption in provider_names.items()
                            if key in eligible and key in active_providers)
            service_changed = projected_catalogue_id != service_id
            previous = provider.get_selected_key()
            if options != provider_options or service_changed:
                selected = intended_provider or ''
                if captured is not None and options:
                    provider.replace_choices([('', 'Оберіть нового постачальника'), *options], selected)
                else:
                    provider.replace_choices(options, selected)
                projected_catalogue_id, provider_options = service_id, options
            if captured is None and intended_provider is None and options:
                intended_provider = provider.get_selected_key()
            if service_changed or previous != provider.get_selected_key():
                refresh_provider()
            elif retained != old_sources:
                refresh_sources()

        def save():
            if captured is not None and not editor.window.get_visible():
                return
            month = editor.text('month').strip()
            try:
                validate_month(month)
            except HouseholdError as error:
                raise ValueError(self._lifecycle_message(error)) from error
            if captured is None:
                self.workflows.validate_context(context)
            else:
                current = self._resolve_captured(context, captured, month)
                provider_id = editor.key('provider')
                if draft_month != month or not provider_id or provider_id == current.assignment.provider_id:
                    raise ValueError('Оберіть іншого постачальника для вказаного місяця.')
            provider_id = editor.key('provider')
            bindings = []
            for key, role in source_fields.items():
                selected = editor.key(key)
                if not selected:
                    source_name = 'регістр' if captured is None else 'джерело'
                    raise ValueError(f'Оберіть {source_name} для кожної складової тарифу')
                if captured is None:
                    stream_id, channel_id = selected
                    identity, operation = 'new', 'single'
                    members = (MeterCapability(stream_id, channel_id, role.unit),)
                else:
                    identity = captured.service_id
                    operation, members = selected
                bindings.append(MeasurementBinding(identity, key[1], role.role_key, month, members, operation))
            billing_method = editor.key('method')
            account_id = editor.key('account')
            plan_id = None if billing_method == 'monthly_amount' else editor.key('plan')
            submission_id = editor.key('submission') or None
            if captured is None:
                command = ServiceSetup(context.household_id, provider_id, account_id, billing_method,
                                       month, editor.key('service'), plan_id=plan_id,
                                       submission_supplier_account_id=submission_id, bindings=tuple(bindings))
            else:
                command = ServiceChange(context.household_id, captured.service_id, provider_id, account_id,
                                        billing_method, month, plan_id=plan_id,
                                        submission_supplier_account_id=submission_id, bindings=tuple(bindings))
            try:
                prepared = self.workflows.prepare_service(command)
                if captured is not None and prepared.service_revision != captured.revision:
                    raise ValueError('Послуга змінилася. Відкрийте форму знову.')
                self.workflows.commit_service(prepared)
            except HouseholdError as error:
                raise ValueError(self._lifecycle_message(error)) from error


        def rebuild(refresh):
            nonlocal updating
            updating = True
            try:
                refresh()
            finally:
                updating = False

        def reset_service():
            nonlocal projected_catalogue_id, intended_provider, submission_edited
            projected_catalogue_id = None
            intended_provider = None
            submission_edited = False
            submission.set_selected_key('')
            discard_draft(provider_dependents)
            refresh_service()

        def provider_changed(*_args):
            if not updating and retain_provider(allow_prompt=True):
                rebuild(refresh_provider)

        def method_changed(*_args):
            if not updating:
                retain_provider()
                discard_draft(('plan',))
                rebuild(refresh_plan)

        def plan_changed(control, _property):
            if not updating and retain_provider():
                draft_sources.clear()
                draft_choices['plan'] = control.get_selected_key()
                rebuild(refresh_sources)

        if service is not None:
            service.connect('notify::selected', lambda *_: rebuild(reset_service))
        month_entry.connect('changed', lambda *_: rebuild(refresh_service))
        provider.connect('notify::selected', provider_changed)
        method.connect('notify::selected', method_changed)
        plan.connect('notify::selected', plan_changed)
        account.connect('notify::selected', remember_choice, 'account')
        submission.connect('notify::selected', submission_changed)
        rebuild(refresh_service)
        editor.action('Підключити' if captured is None else 'Зберегти зміну постачальника', save)
        return editor

    def new(self):
        if not self.allow_presets:
            raise ValueError('Налаштування підключень оселі ще недоступне')
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Нова послуга')
        editor.choice('preset', 'Тип', [(p.key, p.title) for p in BUILT_IN_PRESETS.all()])
        editor.entry('title', 'Назва (наприклад, гаряча вода)')
        editor.entry('month', 'Перший місяць РРРР-ММ', date.today().strftime('%Y-%m'))
        editor.choice('account', 'Рахунок оплати', [(a.account_id, a.title) for a in self.workflows.list_accounts()])
        editor.choice('plan', 'Тарифний план', [(p.plan_id, p.name) for p in self.workflows.list_plans()])
        editor.choice('submission', 'Рахунок подання', [('', 'Не задано')] + [(a.supplier_account_id, a.account_number) for a in self.workflows.list_supplier_accounts()])
        def sources():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            preset = BUILT_IN_PRESETS.get(editor.key('preset'))
            screen = self.workflows.metering_screen()
            assert isinstance(screen, HouseholdMeteringScreen)
            stream_labels, register_labels = meter_captions(screen)
            selected_sources = {}
            for component in preset.components:
                if component.channel_key is None:
                    continue
                channel = next(c for c in preset.channels if c.key == component.channel_key)
                compatible = [(s.stream.stream_id, c.channel_id) for s in screen.streams for c in s.stream.channels if c.role == channel.key and c.unit == channel.unit]
                selected_sources[component.key] = compatible
                editor.choice(('source', component.key), component.title, [(str(i), f'{stream_labels[stream]} · {register_labels[stream][register]}')
                               for i, (stream, register) in enumerate(compatible)])
            def create():
                bindings = tuple((key, *items[int(editor.key(('source', key)))]) for key, items in selected_sources.items())
                try:
                    self.workflows.create_service(context, preset.key, editor.text('title'), editor.text('month'), editor.key('account'), editor.key('plan'), submission_supplier_account_id=editor.key('submission') or None, bindings=bindings)
                except HouseholdError as error:
                    raise ValueError(self._lifecycle_message(error)) from error
            editor.action('Створити послугу з вибраними джерелами', create)
        def stream():
            preset = BUILT_IN_PRESETS.get(editor.key('preset'))
            self.workflows.create_stream(context, tuple(MeasurementChannel(c.key, c.key, c.unit) for c in preset.channels))
            sources()
        editor.action('Створити новий порожній потік для цього типу', stream, close=False)
        editor.action('Обрати наявні джерела / підготувати створення', sources, close=False)
        return editor

    def _month_confirmation(self, editor, prepare, prepare_caption, confirm_caption, *, style=None):
        active = None
        confirm = None

        def invalidate(*_args):
            nonlocal active, confirm
            active = None
            if confirm is not None:
                confirm.set_sensitive(False)
                editor.actions.remove(confirm)
                confirm = None

        def load():
            nonlocal active, confirm
            invalidate()
            try:
                draft = prepare()
            except HouseholdError as error:
                raise ValueError(self._lifecycle_message(error)) from error

            def submit():
                if not editor.window.get_visible():
                    return
                if active is not draft:
                    raise ValueError('Перевірте вказаний місяць і підтвердьте його знову.')
                try:
                    draft()
                except HouseholdError as error:
                    raise ValueError(self._lifecycle_message(error)) from error

            active = draft
            confirm = editor.action(confirm_caption, submit, style=style)

        editor.action(prepare_caption, load, close=False)
        editor.entries['month'].connect('changed', invalidate)

    def assignment(self, service_id):
        if not self.allow_presets:
            raise ValueError('Налаштування підключень оселі ще недоступне')
        editor = self.editor('Призначення з місяця')
        editor.entry('month', 'Місяць РРРР-ММ', date.today().strftime('%Y-%m'))
        context = self.workflows.context
        draft_choices = {}
        choice_handlers = {}

        def remember_choice(control, _property, key):
            draft_choices[key] = control.get_selected_key()

        def load():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.assignment_form(service_id, editor.text('month'))
            accounts = [(a.account_id, a.title) for a in self.workflows.list_accounts()]
            plans = [(p.plan_id, p.name) for p in self.workflows.list_plans()]
            submissions = [('', 'Не задано')] + [(a.supplier_account_id, a.account_number) for a in self.workflows.list_supplier_accounts()]
            for key, caption, items, selected in (
                ('account', 'Рахунок оплати', accounts, form.account_id),
                ('plan', 'План', plans, form.plan_id),
                ('submission', 'Рахунок подання', submissions, form.submission_supplier_account_id or ''),
            ):
                if key in editor.choices:
                    control = editor.choices[key]
                    if draft_choices.get(key) in dict(items):
                        selected = draft_choices[key]
                    else:
                        draft_choices.pop(key, None)
                    with control.handler_block(choice_handlers[key]):
                        control.replace_choices(items, selected)
                else:
                    control = editor.choice(key, caption, items, selected)
                    choice_handlers[key] = control.connect('notify::selected', remember_choice, key)
            return lambda: self.workflows.submit_assignment(replace(
                form, account_id=editor.key('account'), plan_id=editor.key('plan'),
                submission_supplier_account_id=editor.key('submission') or None,
            ))

        self._month_confirmation(editor, load, 'Завантажити місяць', 'Зберегти призначення')
        return editor

    def disable(self, service_id):
        editor = self.editor('Вимкнути послугу')
        context = self.workflows.context
        month = editor.entry('month', 'Останній активний місяць РРРР-ММ')
        summary = label('')
        editor.box.append(summary)
        month.connect('changed', lambda *_: summary.set_text(''))

        def load():
            summary.set_text('')
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.disconnection_form(service_id, editor.text('month'))
            summary.set_text(f'Неактивна з {form.effective_month}')
            return lambda: self.workflows.submit_activity(form)

        self._month_confirmation(editor, load, 'Перевірити', 'Підтвердити вимкнення', style='btn-danger')
        return editor

    def resume(self, service_id):
        editor = self.editor('Відновлення послуги')
        context = self.workflows.context
        editor.entry('month', 'Місяць відновлення РРРР-ММ')
        openings = None
        opening_draft = {}

        def load():
            nonlocal openings
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.resume_form(service_id, editor.text('month'))
            required = tuple(s for s in form.preparation.streams if s.stream.stream_id in form.preparation.required_opening_stream_ids)
            for key in tuple(editor.entries):
                if key != 'month':
                    opening_draft[key] = editor.entries.pop(key).get_text()
            if openings is not None:
                editor.box.remove(openings)
            openings = section()
            editor.box.append(openings)
            for snapshot in required:
                stream_id = snapshot.stream.stream_id
                for channel in snapshot.stream.channels:
                    key = (stream_id, channel.channel_id)
                    editor.entry(key, f'{stream_id} · {channel.role} ({channel.unit})',
                                 opening_draft.get(key, ''), group=openings)

            def submit():
                readings = tuple(
                    (s.stream.stream_id, tuple(ChannelValue(c.channel_id, Decimal(editor.text((s.stream.stream_id, c.channel_id))))
                                               for c in s.stream.channels))
                    for s in required
                )
                self.workflows.submit_resume(form, readings)

            return submit

        self._month_confirmation(editor, load, 'Підготувати початкові показники', 'Відновити')
        return editor

    def defaults(self, service_id):
        if not self.allow_presets:
            raise ValueError('Типові обсяги доступні для попереднього обліку')
        form = self.workflows.defaults_form(service_id)
        editor = self.editor('Типові обсяги послуги')
        service = next(s for s in self.workflows.list_services() if s.service_id == service_id)
        components = tuple(c for c in BUILT_IN_PRESETS.get(service.preset_key).components if c.charge_kind == 'quantity')
        old = {v.key: v.value for v in form.values}
        for component in components:
            editor.entry(component.key, component.title, old.get(component.key, ''))
        editor.action('Зберегти', lambda: self.workflows.submit_defaults(form, tuple(NamedValue(c.key, Decimal(editor.text(c.key))) for c in components)))
        return editor

    def history(self, service_id):
        assignments, activities = self.workflows.service_histories(service_id)
        editor = self.editor('Історія послуги')
        for assignment in assignments:
            editor.box.append(label(f'{assignment.effective_month}: {assignment.account_id} · {assignment.plan_id} · подання {assignment.submission_supplier_account_id or "—"}'))
        for activity in activities:
            editor.box.append(label(f'{activity.effective_month}: {"активна" if activity.active else "вимкнена"}'))
        return editor
