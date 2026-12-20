"""Household service configuration."""
# pyright: reportMissingImports=false
from dataclasses import replace
from datetime import date
from decimal import Decimal

from gi.repository import Gtk

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.household_workflow import kyiv_clock
from application.desktop.metering_contract import HouseholdMeteringScreen
from application.household_storage import (
    NewPaymentAccount,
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
from gtk_ui.controls import KeyDropDown, OverflowMenu, button, label
from gtk_ui.form_style import (
    action_button,
    card_header,
    choice_row,
    content_card,
    details_table,
    field_row,
    section,
)
from presentation.household_display import (
    distinct_labels,
)

from .accounts import account_labels, balance_label, supplier_account_labels
from .meter_labels import meter_captions, selectable_meter_streams
from .page import HouseholdPage, details_section, has_selected_household

SERVICES_TITLE = 'Послуги оселі'
ACCOUNT_DIRECTORY_TITLE = 'Рахунки оселі'


class GtkHouseholdServices(HouseholdPage):
    footer_close = False

    def __init__(self, workflows, on_success, *, allow_presets=True, open_account=None):
        super().__init__(workflows, on_success)
        self.allow_presets = allow_presets
        self.open_account = open_account
        self.service_id = None
        self.show_accounts = False

    def show_list(self):
        self.service_id = None
        self.show_accounts = False
        self.refresh()

    def show_directory(self, context):
        self.workflows.validate_context(context)
        self.show_accounts = True
        self.refresh()

    def show_service(self, context, service_id):
        self.workflows.validate_context(context)
        self.service_id = service_id
        self.refresh()

    def refresh(self):
        self.start(SERVICES_TITLE)
        if not has_selected_household(self.workflows):
            self.content.append(label('Оберіть оселю'))
            return
        context = self.workflows.context
        services = self.workflows.list_services()
        self.add('catalogue' if self.allow_presets else 'new', 'Додати послугу',
                 lambda: self._open_retained(context, self.connect_catalogue),
                 style='btn-primary')
        if self.allow_presets:
            self.add('new', 'Додати послугу за шаблоном', lambda: self._open_retained(context, self.new))
        month = kyiv_clock().strftime('%Y-%m')
        accounts = self.workflows.list_accounts()
        captions = account_labels(self.workflows, accounts)
        names = distinct_labels([(service.service_id, service.title) for service in services])
        providers = distinct_labels([(p.supplier_id, p.name) for p in self.workflows.list_suppliers()])
        links = {link.supplier_account_id: link.supplier_id for link in self.workflows.list_supplier_accounts()}
        account_providers = {a.account_id: links.get(a.supplier_account_id) for a in accounts}
        plans = distinct_labels([(p.plan_id, p.name) for p in self.workflows.list_plans()])
        histories = {s.service_id: self.workflows.service_histories(s.service_id)[0] for s in services}
        current = {
            sid: max((row for row in rows if row.effective_month <= month),
                     key=lambda row: row.effective_month, default=None)
            for sid, rows in histories.items()
        }
        balances = {account_id: balance_label(self.workflows.account_settlement(account_id))
                    for account_id in captions}
        if self.show_accounts:
            self.start(ACCOUNT_DIRECTORY_TITLE, parent_title=SERVICES_TITLE)
            self.add('back', '← Назад', self.show_list)
            self.account_directory(context, captions, balances)
            return
        service = next((s for s in services if s.service_id == self.service_id), None)
        if service is None:
            self.add('accounts', 'Усі рахунки', lambda: self.show_directory(context))
            if not services:
                self.content.append(label('Підключень ще немає'))
            for item in services:
                assignment = current[item.service_id]
                summary = 'На поточний місяць послугу не налаштовано'
                if assignment:
                    account_id = assignment.account_id
                    related = sum(row is not None and row.account_id == account_id
                                  for row in current.values())
                    status = balances[account_id]
                    if related > 1:
                        status += ' · Спільний рахунок'
                    provider = providers.get(assignment.provider_id or account_providers[assignment.account_id] or '', 'Без постачальника')
                    summary = f'{provider} · {status}'
                self.service_card(context, item.service_id, names[item.service_id], summary)
            return

        service_title = names[service.service_id]
        self.start(service_title, parent_title=SERVICES_TITLE)
        account_parent = self.account_parent(service_title)
        self.add('back', '← Назад', self.show_list)
        card = content_card()
        menu = OverflowMenu(card=True)
        header = card_header('Налаштування послуги')
        header.append(menu)
        card.append(header)
        assignment = current[service.service_id]
        if assignment:
            if assignment.submission_supplier_account_id:
                submissions = supplier_account_labels(self.workflows)
                card.append(label('Подання показників · ' + submissions.get(
                    assignment.submission_supplier_account_id, 'Рахунок недоступний')))
            self.account_card(context, 'Поточний платіжний рахунок', assignment.account_id,
                              captions, balances, account_parent)
            provider = providers.get(assignment.provider_id or account_providers[assignment.account_id] or '', 'Без постачальника')
            card.append(label(provider))
            if assignment.billing_method == 'monthly_amount':
                card.append(label('Щомісячна сума від постачальника'))
            else:
                card.append(label(f'Тариф: {plans.get(assignment.plan_id or "", "не задано")}'))
        else:
            self.content.append(label('На поточний місяць послугу не налаштовано'))
        _, activity = self.workflows.service_histories(service.service_id)
        active = max((row for row in activity if row.effective_month <= month),
                     key=lambda row: row.effective_month, default=None)
        if active is None or not active.active:
            self.content.append(label('Послуга неактивна в поточному місяці'))
        assignments = histories[service.service_id]
        historical_ids = set(self.workflows.displaced_account_ids(context, service.service_id))
        for row in assignments:
            if row.effective_month > month:
                self.account_card(context, f'Запланований рахунок з {row.effective_month}',
                                  row.account_id, captions, balances, account_parent)
            else:
                historical_ids.add(row.account_id)
        historical_ids.update(charge.account_id for period in self.workflows.history().periods
                              for charge in period.charges if charge.service_id == service.service_id)
        if assignment:
            historical_ids.discard(assignment.account_id)
        for account_id in captions:
            if account_id in historical_ids:
                self.account_card(context, 'Попередній платіжний рахунок', account_id, captions, balances, account_parent)
        self.box.append(card)
        self.content = card
        if assignments and self.open_account is not None:
            replacement_month = month if assignment else min(row.effective_month for row in assignments)
            self.add('replace-account', 'Змінити платіжний рахунок',
                     lambda: self.replace_account(context, service, replacement_month, captions))
        presets = {(preset.key, preset.version) for preset in BUILT_IN_PRESETS.all()}
        preset_service = (self.allow_presets and service.catalog_service_id is None
                          and (service.preset_key, service.preset_version) in presets)
        canonical = service.catalog_service_id is not None
        if canonical or preset_service:
            self.add((service.service_id, 'binding'), 'Прив’язати лічильники',
                     lambda: self.meter_bindings(context, service, month), menu=menu)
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
            self.add((service.service_id, action), caption, lambda c=callback: self._open_retained(context, c, service.service_id), menu=menu)

    def meter_bindings(self, context, service, month):
        self._require_service(context, service)
        editor = self.editor('Прив’язка лічильників')
        button(editor.actions, 'Закрити', editor.window.destroy)
        editor.entry('month', 'Місяць набуття чинності РРРР-ММ', month)
        fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        editor.box.append(fields)
        drafts = {}

        def load():
            self._require_service(context, service)
            form = self.workflows.meter_binding_form(context, service.service_id, editor.text('month'))
            month_draft = drafts.setdefault(form.month, {})
            checks = {}
            while child := fields.get_first_child():
                fields.remove(child)
            current = {b.component_key: {(source.stream_id, source.channel_id) for source in b.sources}
                       for b in form.bindings}
            for component in form.components:
                group = section(component.title)
                fields.append(group)
                compatible = [choice for choice in form.choices if choice.unit == component.unit]
                if not compatible:
                    group.add(label('Немає сумісних лічильників'))
                captions = distinct_labels([
                    (str(i), 'Лічильник' + choice.caption[len(choice.stream_id):]
                     if choice.caption == choice.stream_id or choice.caption.startswith(choice.stream_id + ' · ')
                     else choice.caption or 'Лічильник')
                    for i, choice in enumerate(compatible)
                ])
                for i, choice in enumerate(compatible):
                    identity = (choice.stream_id, choice.channel_id)
                    key = (component.component_key, *identity)
                    check = Gtk.CheckButton()
                    check.set_active(month_draft.get(key, identity in current.get(component.component_key, ())))
                    check.connect('toggled', lambda control, key=key: month_draft.update({key: control.get_active()}))
                    field_row(group, f'{captions[str(i)]} ({choice.unit})', check)
                    checks[key] = check

            def submit():
                self._require_service(context, service)
                bindings = []
                for component in form.components:
                    sources = tuple(MeterCapability(choice.stream_id, choice.channel_id, choice.unit)
                                    for choice in form.choices
                                    if (check := checks.get((component.component_key, choice.stream_id, choice.channel_id)))
                                    is not None and check.get_active())
                    if sources:
                        bindings.append(MeasurementBinding(service.service_id, component.component_key,
                                                           component.role_key, form.month, sources,
                                                           'SUM' if len(sources) > 1 else 'single'))
                    elif current.get(component.component_key) and any(
                        key[0] == component.component_key and key[1:] in current[component.component_key]
                        for key in checks
                    ):
                        raise ValueError(f'Оберіть лічильник для складової «{component.title}».')
                self.workflows.submit_meter_bindings(form, tuple(bindings))

            return submit

        self._month_confirmation(editor, load, 'Завантажити місяць', 'Зберегти прив’язки')
        return editor

    def service_card(self, context, service_id, title, summary):
        self.content = content_card()
        self.box.append(self.content)
        self.content.append(card_header(title))
        self.content.append(label(summary))
        key = (service_id, 'open')
        self.add(key, 'Детально', lambda: self.show_service(context, service_id))
        self.controls[key].update_property([Gtk.AccessibleProperty.LABEL], [f'Детально · {title}'])

    def _open_retained(self, context, action, *args):
        self.workflows.validate_context(context)
        return action(*args)

    @staticmethod
    def account_parent(origin):
        return f'{SERVICES_TITLE} > {origin}'

    def account_card(self, context, title, account_id, captions, balances, parent_title):
        self.content = section(title, card=True)
        self.box.append(self.content)
        self.content.append(label(captions[account_id]))
        self.content.append(label(balances[account_id]))
        if self.open_account:
            self.add(('account', title, account_id), 'Деталі рахунку',
                     lambda: self.open_account(context, account_id, parent_title))

    def account_directory(self, context, captions, balances):
        if captions:
            headings = ('Рахунок', 'Баланс', 'Дії') if self.open_account else ('Рахунок', 'Баланс')
            table = details_table(
                headings, ((caption, balances[account_id]) for account_id, caption in captions.items()),
                expanding_columns=(0,),
            )
            self.box.append(table)
            if self.open_account:
                parent_title = self.account_parent(ACCOUNT_DIRECTORY_TITLE)
                for row, (account_id, caption) in enumerate(captions.items(), 1):
                    control = action_button('Деталі рахунку', 'btn-secondary')
                    control.set_valign(Gtk.Align.CENTER)
                    control.get_child().set_wrap(True)
                    control.update_property([Gtk.AccessibleProperty.LABEL], [f'Деталі рахунку · {caption}'])
                    control.connect('clicked', lambda _button, aid=account_id: self.invoke(
                        lambda: self.open_account(context, aid, parent_title)))
                    table.attach(control, 2, row, 1, 1)
                    self.controls[account_id] = control
        else:
            self.content.append(label('Рахунків ще немає'))
        self.content = section('Керування рахунками', card=True)
        self.box.append(self.content)
        self.add('supplier', 'Новий постачальник', lambda: self.account_setup(context, 'supplier'))
        self.add('supplier_account', 'Новий особовий рахунок',
                 lambda: self.account_setup(context, 'supplier_account'))
        self.add('account', 'Новий фінансовий рахунок', lambda: self.account_setup(context, 'account'))

    def account_setup(self, context, kind):
        self.workflows.validate_context(context)
        if kind == 'supplier':
            editor = self.editor('Постачальник')
            editor.entry('name', 'Назва')
            editor.action('Створити', lambda: self.workflows.create_supplier(context, editor.text('name')))
        elif kind == 'supplier_account':
            editor = self.editor('Особовий рахунок постачальника')
            providers = distinct_labels([(p.supplier_id, p.name) for p in self.workflows.list_suppliers()])
            editor.choice('supplier', 'Постачальник', list(providers.items()))
            editor.entry('number', 'Номер')
            editor.action('Створити', lambda: self.workflows.create_supplier_account(
                context, editor.key('supplier'), editor.text('number')))
        else:
            editor = self.editor('Фінансовий рахунок')
            links = supplier_account_labels(self.workflows)
            editor.entry('title', 'Назва')
            editor.choice('supplier_account', 'Особовий рахунок', [('', 'Не задано'), *links.items()])
            editor.action('Створити', lambda: self.workflows.create_account(
                context, editor.text('title'), editor.key('supplier_account') or None))
        return editor

    def replace_account(self, context, service, month, captions):
        self._require_service(context, service)
        accounts = {a.account_id: a for a in self.workflows.list_accounts()}
        providers = distinct_labels([(p.supplier_id, p.name) for p in self.workflows.list_suppliers()])
        editor = self.editor('Змінити платіжний рахунок')
        editor.entry('month', 'Місяць набуття чинності РРРР-ММ', month)
        target = editor.choice('target', 'Платіжний рахунок', [('', 'Створити новий'), *captions.items()])
        title = editor.entry('title', 'Назва нового рахунку')
        provider = editor.choice('provider', 'Постачальник нового рахунку',
                                 [('', 'Без постачальника'), *providers.items()])
        number = editor.entry('number', 'Номер нового рахунку')
        summary = label('')
        editor.box.append(summary)
        preview = None

        def invalidate(*_args):
            nonlocal preview
            preview = None
            summary.set_visible(False)
            confirm.set_sensitive(False)

        def prepare():
            nonlocal preview
            invalidate()
            key = editor.key('target')
            draft = accounts[key] if key else NewPaymentAccount(
                editor.text('title'), editor.key('provider') or None, editor.text('number') or None)
            preview = self.workflows.preview_account_replacement(context, service, editor.text('month'), draft)
            new_caption = (captions[key] if key else ' · '.join(filter(None, (
                draft.title, providers.get(draft.supplier_id or '', 'Без постачальника'), draft.account_number))))
            interval = f' до {preview.next_assignment_month} (не включно)' if preview.next_assignment_month else ''
            summary.set_label(f'{captions[preview.old_account.account_id]} → {new_caption}\n'
                              f'З {preview.effective_month}{interval}')
            summary.set_visible(True)
            confirm.set_sensitive(True)

        def submit():
            if preview is not None:
                self.workflows.confirm_account_replacement(preview)

        editor.action('Переглянути зміну', prepare, close=False)
        confirm = editor.action('Підтвердити заміну', submit)
        for entry in (editor.entries['month'], title, number):
            entry.connect('changed', invalidate)
        provider.connect('notify::selected', invalidate)

        def select(*_args):
            creating = not target.get_selected_key()
            for control in (title, provider, number):
                control.set_sensitive(creating)
            invalidate()

        target.connect('notify::selected', select)
        select()
        return editor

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
        installations = self.workflows.meter_installations(context)
        stream_labels, register_labels = meter_captions(screen, installations)
        selectable = selectable_meter_streams(screen, installations)
        selectable_ids = {snapshot.stream.stream_id for snapshot in selectable}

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
                            for snapshot in selectable for register in snapshot.stream.channels
                            if register.unit == role.unit
                        ]
                    else:
                        def caption(source):
                            return f'{stream_labels[source.stream_id]} · {register_labels[source.stream_id][source.channel_id]}'

                        registers: list[tuple[tuple[str, tuple[MeterCapability, ...]], str]] = [
                            (('single', (source,)), caption(source))
                            for snapshot in selectable for register in snapshot.stream.channels
                            if register.unit == role.unit
                            for source in (MeterCapability(snapshot.stream.stream_id, register.channel_id, register.unit),)
                        ]
                        sums = dict.fromkeys(tuple(binding.sources) for binding in retained
                                             if binding.operation == 'SUM'
                                             and all(source.unit == role.unit and source.stream_id in selectable_ids
                                                     for source in binding.sources))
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
            installations = self.workflows.meter_installations(context)
            stream_labels, register_labels = meter_captions(screen, installations)
            selectable = selectable_meter_streams(screen, installations)
            selected_sources = {}
            for component in preset.components:
                if component.channel_key is None:
                    continue
                channel = next(c for c in preset.channels if c.key == component.channel_key)
                compatible = [(s.stream.stream_id, c.channel_id) for s in selectable for c in s.stream.channels if c.role == channel.key and c.unit == channel.unit]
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
        editor.action('Підготувати облік без лічильника', stream, close=False)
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
            accounts = list(account_labels(self.workflows, self.workflows.list_accounts()).items())
            plans = list(distinct_labels([(p.plan_id, p.name) for p in self.workflows.list_plans()]).items())
            submissions = [('', 'Не задано'), *supplier_account_labels(self.workflows).items()]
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
            meter_names, zone_names = meter_captions(self.workflows.metering_screen(), self.workflows.meter_installations(context))
            for snapshot in required:
                stream_id = snapshot.stream.stream_id
                for channel in snapshot.stream.channels:
                    key = (stream_id, channel.channel_id)
                    editor.entry(key, f'{meter_names[stream_id]} · {zone_names[stream_id][channel.channel_id]}',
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
        accounts = account_labels(self.workflows, self.workflows.list_accounts())
        plan_names = {p.plan_id: p.name for p in self.workflows.list_plans()}
        plan_names.update((p.plan_id, p.name) for p in self.workflows.list_service_tariff_plans())
        plans = distinct_labels(list(plan_names.items()))
        submissions = supplier_account_labels(self.workflows)
        details_section(
            editor.box, 'Призначення',
            ('З місяця', 'Платіжний рахунок', 'Тариф', 'Рахунок подання показників'),
            tuple((assignment.effective_month,
                   accounts.get(assignment.account_id, 'Рахунок недоступний'),
                   plans.get(assignment.plan_id, 'Не задано'),
                   submissions.get(assignment.submission_supplier_account_id, 'Не задано'))
                  for assignment in assignments),
            'Призначень ще немає', expanding_columns=(1, 2, 3),
        )
        details_section(
            editor.box, 'Активність', ('З місяця', 'Стан'),
            tuple((activity.effective_month, 'Активна' if activity.active else 'Неактивна')
                  for activity in activities),
            'Змін активності ще немає', expanding_columns=(1,),
        )
        return editor
