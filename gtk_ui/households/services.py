"""Household service configuration."""
# pyright: reportMissingImports=false
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from gi.repository import Gtk

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.household_workflow import kyiv_clock
from application.household_storage import (
    NewPaymentAccount,
    ServiceChange,
    ServiceSetup,
)
from core.catalog import ChargeKind
from core.households import (
    HouseholdError,
    MeasurementBinding,
    has_distinct_meter_choices,
    meter_group_options,
    physical_binding_operation,
    physical_meter,
    validate_month,
)
from core.metering import ChannelValue
from core.period_workflow import NamedValue
from core.service_presets import BUILT_IN_PRESETS
from gtk_ui.controls import KeyDropDown, OverflowMenu, button, label
from gtk_ui.form_style import (
    FormFeedback,
    action_button,
    card_header,
    choice_row,
    content_card,
    details_table,
    field_row,
    section,
)
from gtk_ui.views import GtkEditor, GtkFormArea
from presentation.household_display import (
    distinct_labels,
)
from presentation.households.account_labels import account_labels
from presentation.households.meter_labels import (
    meter_captions,
    meter_title,
    tariff_channel_captions,
)
from presentation.households.meters import new_meter_editor
from presentation.households.readings import (
    endpoint_fields,
    endpoint_readings,
    physical_date,
)
from presentation.households.selection import has_selected_household
from presentation.households.terminal import terminal_editor

from .accounts import balance_label, supplier_account_labels
from .page import HouseholdPage, details_section

SERVICES_TITLE = 'Послуги оселі'
ACCOUNT_DIRECTORY_TITLE = 'Рахунки оселі'


class GtkHouseholdServices(HouseholdPage):
    def __init__(self, workflows, on_success, *, open_account=None):
        super().__init__(workflows, on_success)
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
        self.add('new', 'Додати послугу',
                 lambda: self._open_retained(context, self.connect_catalogue),
                 role='primary')
        today = kyiv_clock().date()
        month = today.strftime('%Y-%m')
        accounts = self.workflows.list_accounts()
        captions = account_labels(self.workflows, accounts)
        visible = [item for item in services if (item.starts_on is None or item.starts_on <= today)
                   and (item.ends_on is None or today < item.ends_on)]
        names = distinct_labels([(item.service_id, item.title) for item in visible])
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
            if not visible:
                self.content.append(label('Підключень ще немає'))
            for item in visible:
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
            for item in services:
                if item.ends_on is not None and item.ends_on <= today:
                    self._add_pending_finals(context, item)
            return

        service_title = names.get(service.service_id, service.title)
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
        preset_service = (service.catalog_service_id is None
                          and (service.preset_key, service.preset_version) in presets)
        canonical = service.catalog_service_id is not None
        if canonical or preset_service:
            self.add((service.service_id, 'binding'), 'Прив’язати лічильники',
                     lambda: self.meter_bindings(context, service, month), menu=menu)
        if canonical and (service.ends_on is None or today < service.ends_on):
            self.add((service.service_id, 'switch'), 'Змінити постачальника',
                     lambda s=service: self._catalogue_editor(context, s), menu=menu)
            self.add((service.service_id, 'cease'),
                     'Припинити споживання ресурсу' if assignment and assignment.billing_method == 'metered' else 'Припинити послугу',
                     lambda s=service: self._cease(context, s), role='danger', menu=menu)
        if not canonical and assignment is not None and assignment.billing_method == 'metered':
            self.add((service.service_id, 'cease'), 'Припинити споживання ресурсу',
                     lambda: self._cease(context, service), menu=menu, role='danger')
        if service.starts_on is not None:
            card.append(label(f'Постачання з {service.starts_on:%Y-%m-%d}'))
        if service.ends_on is not None:
            card.append(label(f'Постачання до {service.ends_on - timedelta(days=1):%Y-%m-%d} включно'))
        self._add_pending_finals(context, service)
        for action, caption, callback in (
            ('assignment', 'Рахунок і план з місяця', self.assignment),
            ('disable', 'Останній активний місяць', self.disable),
            ('resume', 'Відновити з місяця', self.resume),
            ('defaults', 'Типові обсяги', self.defaults),
            ('history', 'Історія призначень', self.history),
        ):
            if action in ('assignment', 'defaults') and not preset_service:
                continue
            if action == 'disable' and (canonical or (assignment and assignment.billing_method == 'metered')):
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
            checks = []
            while child := fields.get_first_child():
                fields.remove(child)
            current = {binding.component_key: binding for binding in form.bindings}
            components = {component.component_key: component for component in form.components}
            if not form.groups:
                warning = FormFeedback()
                warning.add_css_class('reminder-banner')
                warning.set_text('Немає сумісних лічильників.')
                fields.append(warning)
            for group in form.groups:
                section_widget = section(' · '.join(components[key].title for key in group.component_keys))
                fields.append(section_widget)
                unavailable = any(
                    key in current and not set(current[key].sources) <= {
                        choice.sources[index] for choice in group.choices
                    } for index, key in enumerate(group.component_keys)
                )
                if not group.choices or unavailable:
                    warning = FormFeedback()
                    warning.add_css_class('reminder-banner')
                    warning.set_text(
                        'Вибір нових лічильників замінить попередню прив’язку, '
                        'що містить недоступні лічильники.' if group.choices
                        else 'Немає сумісних лічильників.'
                    )
                    section_widget.add(warning)
                captions = distinct_labels([
                    (choice.installation_id,
                     'Лічильник' if choice.caption in ('', choice.sources[0].stream_id) else choice.caption)
                    for choice in group.choices
                ])
                group_checks = []
                checks.append((group, group_checks))
                for choice in group.choices:
                    key = (group.component_keys, choice.installation_id)
                    initially_selected = all(
                        component in current and source in current[component].sources
                        for component, source in zip(group.component_keys, choice.sources, strict=True)
                    )
                    check = Gtk.CheckButton()
                    check.set_active(month_draft.get(key, initially_selected))
                    check.connect('toggled', lambda control, key=key: month_draft.update({key: control.get_active()}))
                    units = ', '.join(dict.fromkeys(components[key].unit for key in group.component_keys))
                    field_row(section_widget, f'{captions[choice.installation_id]} ({units})', check)
                    group_checks.append((choice, check, initially_selected))

            def submit():
                self._require_service(context, service)
                bindings = []
                for group, group_checks in checks:
                    if all(check.get_active() == initial for _, check, initial in group_checks):
                        continue
                    selected = [choice.sources for choice, check, _ in group_checks if check.get_active()]
                    if not selected:
                        raise ValueError('Оберіть лічильник для кожної групи.')
                    for key, sources in zip(group.component_keys, zip(*selected, strict=True), strict=True):
                        bindings.append(MeasurementBinding(
                            service.service_id, key, components[key].role_key, form.month, sources,
                            physical_binding_operation(sources, form.bindings),
                        ))
                self.workflows.submit_meter_bindings(form, tuple(bindings))

            return submit if any(group.choices for group in form.groups) else None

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

    def _terminal_form(self, title):
        return self.editor(title, dismiss='Скасувати')

    def _add_pending_finals(self, context, service):
        def pending_finals():
            return {pending for item in self.workflows.meter_installations(context) for pending in item.pending_finals
                    if pending.service_id == service.service_id and pending.actionable}

        def open_final(pending):
            def validate():
                if pending not in pending_finals():
                    raise ValueError('Стан обліку змінився. Відкрийте розділ знову.')

            validate()
            return terminal_editor(
                self.workflows, self._terminal_form, context, service.service_id, pending=pending, revalidate=validate,
            )

        unique = {}
        for pending in sorted(pending_finals(), key=lambda row: (row.stream_id, row.episode_id)):
            unique.setdefault((pending.month, pending.resource_stop), pending)
        for key, pending in sorted(unique.items()):
            caption = f'Кінцеві показники за {pending.month}'
            if service.ends_on is not None and pending.closure_date == service.ends_on:
                caption = f'{service.title} · Передати показники за {pending.closure_date:%Y-%m-%d}'
            self.add((service.service_id, 'final-readings', key), caption,
                     lambda target=pending: open_final(target))

    def _cease(self, context, captured, initial_month=''):
        self._require_service(context, captured)
        history, _ = self.workflows.service_histories(captured.service_id)
        initial_date = None
        if initial_month:
            cutoff = date.fromisoformat(initial_month + '-01')
            initial_date = cutoff - timedelta(days=1)
        month = initial_date.isoformat()[:7] if initial_date else kyiv_clock().strftime('%Y-%m')
        assignment = next((row for row in reversed(history) if row.effective_month <= month), None)
        if assignment is not None and assignment.billing_method == 'metered':
            return terminal_editor(
                self.workflows, self._terminal_form, context, captured.service_id, initial_date=initial_date,
                revalidate=lambda: self._require_service(context, captured),
            )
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
        confirm = editor.action('Підтвердити припинення', submit, role='danger')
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
        switch_day_group = None
        if captured is not None:
            switch_day_group = section()
            editor.box.add(switch_day_group)
            editor.entry('switch_date', 'Дата зміни РРРР-ММ-ДД (необов’язково)', group=switch_day_group)
            switch_day_group.set_visible(False)
        month_warning = FormFeedback()
        month_warning.add_css_class('form-error')
        month_warning.set_visible(False)
        editor.box.add(month_warning)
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
        warning = FormFeedback()
        warning.add_css_class('reminder-banner')
        sources.append(warning)

        def install_meter():
            if context != self.workflows.context:
                update_submit()
                return
            new_meter_editor(
                self.workflows,
                lambda title: GtkEditor(title, lambda: rebuild(refresh_sources), editor.window),
                context, month=editor.text('month').strip(), catalog_service_id=catalogue_id(),
            ).present()

        install_actions = editor.page.add_actions()
        editor.page.body.reorder_child_after(install_actions, sources)
        editor.page.body.reorder_child_after(editor.actions, install_actions)
        button(install_actions, 'Встановити лічильник', install_meter)
        compatible_plans = {}
        updating = False
        draft_choices = {}
        draft_sources = {}
        submission_edited = False
        retained = ()
        missing_meters = ''
        can_install = False
        draft_month = None
        incumbent_metered = False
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

        def update_submit():
            if switch_day_group is not None:
                switch_day_group.set_visible(draft_month is not None and incumbent_metered
                                             and method.get_selected_key() == 'metered')
            selected = [editor.key(key) if editor.choices[key].get_selected_key() else ()
                        for key in source_fields]
            members = [member for identities in selected for member in identities]
            duplicate = len(members) != len(set(members))
            message = missing_meters or ('Оберіть різні лічильники для різних груп.' if duplicate else '')
            warning.set_text(message)
            warning.set_visible(bool(message))
            install_actions.set_visible(can_install)
            ready = (draft_month is not None and context == self.workflows.context and bool(provider.get_selected_key())
                     and bool(account.get_selected_key())
                     and (method.get_selected_key() == 'monthly_amount' or bool(plan.get_selected_key()))
                     and not message and all(selected))
            if editor.save is not None:
                editor.save.set_sensitive(ready)

        def refresh_sources():
            nonlocal source_rows, missing_meters, can_install
            sources.remove(source_rows)
            source_rows = section()
            sources.remove(warning)
            sources.append(source_rows)
            sources.append(warning)
            for key in source_fields:
                del editor.choices[key]
            source_fields.clear()
            tariff = compatible_plans.get(plan.get_selected_key())
            missing_meters = ''
            can_install = False
            options_by_group = ()
            if tariff is not None and method.get_selected_key() == 'metered' and draft_month:
                if context != self.workflows.context:
                    update_submit()
                    return
                installs = self.workflows.meter_installations(context)
                captions = {item.installation_id: meter_title(item) for item in installs}
                meters = []
                for item in installs:
                    first = next(episode for episode in item.snapshot.episodes
                                 if episode.episode_id == item.episode_ids[0])
                    meter = physical_meter(item.installation_id, item.catalog_service_id, item.installed,
                                           first.opening.month, item.snapshot, context.household_id, draft_month)
                    if meter is not None and item.catalog_service_id is not None:
                        meters.append(replace(meter, channels=tuple(
                            (number, replace(source, unit='—')) for number, source in meter.channels
                        )))
                try:
                    options_by_group = meter_group_options(tariff, tuple(meters), retained)
                except HouseholdError as error:
                    missing_meters = str(error)
                else:
                    unmet = [group for group, options in options_by_group if not options]
                    if unmet:
                        requirements = []
                        roles = {role.role_key: role for role in tariff.measurement_roles}
                        for group in unmet:
                            registers = dict.fromkeys(
                                f'{roles[key].title} ({roles[key].unit})'
                                for _, key, _, _ in sorted(group.components, key=lambda component: int(component[2]))
                            )
                            requirements.append(f'{services[group.resource]} · {", ".join(registers)}')
                        can_install = True
                        missing_meters = ('Немає сумісних встановлених лічильників для цього тарифу. '
                                          'Потрібні регістри: ' + '; '.join(requirements) + '.')
                    elif not has_distinct_meter_choices(tuple(tuple(options) for _, options in options_by_group)):
                        can_install = True
                        missing_meters = 'Для цього тарифу потрібні окремі лічильники для різних груп.'
                for position, (group, options) in enumerate(options_by_group, 1):
                    if not options:
                        continue
                    key = ('source', group.identity)
                    draft_key = (tariff.plan_id, group.identity)
                    control = KeyDropDown()
                    names = distinct_labels([
                        (identities, ('Сума: ' if len(identities) > 1 else '')
                         + ' + '.join(captions[identity] for identity in identities))
                        for identities in options
                    ])
                    control.replace_choices([('', 'Оберіть лічильник'), *names.items()],
                                            draft_sources.get(draft_key, ''))
                    control.connect('notify::selected', remember_source, draft_key)
                    control.connect('notify::selected', lambda *_: update_submit())
                    caption = ('Лічильник' if len(options_by_group) == 1
                               else f'Лічильник · група {group.identity or position}')
                    choice_row(source_rows, caption, control)
                    editor.choices[key] = control
                    source_fields[key] = group, options
            sources.set_visible(bool(source_fields) or bool(missing_meters))
            update_submit()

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
            nonlocal incumbent_metered
            month = editor.text('month').strip()
            service_id = catalogue_id()
            draft_month = None
            try:
                validate_month(month)
            except ValueError:
                month_warning.set_text('Вкажіть дійсний місяць у форматі РРРР-ММ.')
                month_warning.set_visible(True)
                refresh_sources()
                return
            month_warning.set_text('')
            month_warning.set_visible(False)
            if context != self.workflows.context:
                update_submit()
                return
            current_provider = None
            if captured is not None:
                assert incumbent is not None
                try:
                    current = self._resolve_captured(context, captured, month)
                except ValueError:
                    incumbent.set_text('')
                    refresh_sources()
                    return
                incumbent_metered = current.assignment.billing_method == 'metered'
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
            else:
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
            for key, (group, options) in source_fields.items():
                selected = editor.key(key)
                if selected not in options:
                    raise ValueError('Оберіть сумісний встановлений лічильник.')
                identity = captured.service_id if captured is not None else 'new'
                for (component, role, _, _), members in zip(group.components, options[selected], strict=True):
                    operation = physical_binding_operation(members, retained)
                    bindings.append(MeasurementBinding(identity, component, role, month, members, operation))
            billing_method = editor.key('method')
            account_id = editor.key('account')
            plan_id = None if billing_method == 'monthly_amount' else editor.key('plan')
            submission_id = editor.key('submission') or None
            if captured is None:
                command = ServiceSetup(context.household_id, provider_id, account_id, billing_method,
                                       month, editor.key('service'), plan_id=plan_id,
                                       submission_supplier_account_id=submission_id, bindings=tuple(bindings),
                                       installation_context=context)
            else:
                switch_date = None
                if switch_day_group is not None and switch_day_group.get_visible():
                    switch_date = physical_date(editor, 'switch_date')
                command = ServiceChange(context.household_id, captured.service_id, provider_id, account_id,
                                        billing_method, month, plan_id=plan_id,
                                        submission_supplier_account_id=submission_id, bindings=tuple(bindings),
                                       installation_context=context, switch_date=switch_date)
            try:
                prepared = self.workflows.prepare_service(command)
                if captured is not None and prepared.service_revision != captured.revision:
                    raise ValueError('Послуга змінилася. Відкрийте форму знову.')
                if prepared.handoff is not None:
                    self._confirm_provider_handoff(editor, context, captured, prepared, accounts)
                    return
                self.workflows.commit_service(prepared)
                self.changed()
                editor.window.destroy()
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
        account.connect('notify::selected', lambda *_: update_submit())
        submission.connect('notify::selected', submission_changed)
        rebuild(refresh_service)
        button(editor.actions, 'Скасувати', editor.window.destroy)
        editor.action('Підключити' if captured is None else 'Зберегти зміну постачальника',
                      save, close=False, role='primary')
        update_submit()
        return editor

    def _confirm_provider_handoff(self, parent, context, service, prepared, accounts):
        handoff = prepared.handoff
        assert handoff is not None
        day = handoff.closure_date
        captions = account_labels(self.workflows, accounts)
        old_account = handoff.services[0][1]
        editor = self.editor('Передача показників новому постачальнику')
        editor.window.set_transient_for(parent.window)
        editor.window.set_modal(True)
        editor.box.append(label(f'До {day - timedelta(days=1):%Y-%m-%d} включно · {captions[old_account]}'))
        editor.box.append(label(f'З {day:%Y-%m-%d} · {captions[prepared.command.account_id]}'))
        keys = ()
        if handoff.actionable:
            readings = editor.page.add_section('Показники на дату зміни')
            editor.page.body.reorder_child_after(editor.actions, readings)
            keys = endpoint_fields(editor, GtkFormArea(readings), self.workflows, context, handoff, {})
            if not keys:
                readings.append(label('Усі потрібні показники вже збережені.'))
        else:
            editor.box.append(label('Показники можна буде внести з дати зміни постачальника.'))

        def submit():
            if not parent.window.get_visible():
                raise ValueError('Відкрийте форму зміни постачальника знову.')
            self._require_service(context, service)
            successor = self.workflows.commit_service(prepared, readings=endpoint_readings(editor, keys))
            self.service_id = successor.service_id if handoff.actionable else service.service_id
            parent.window.destroy()

        button(editor.actions, 'Назад', editor.window.destroy)
        editor.action('Підтвердити передачу' if handoff.actionable else 'Запланувати зміну', submit)
        editor.window.present()

    def _month_confirmation(self, editor, prepare, prepare_caption, confirm_caption, *, role=None):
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
                if draft is None or active is not draft:
                    raise ValueError('Перевірте вказаний місяць і підтвердьте його знову.')
                try:
                    draft()
                except HouseholdError as error:
                    raise ValueError(self._lifecycle_message(error)) from error

            active = draft
            confirm = editor.action(confirm_caption, submit, role=role)
            confirm.set_sensitive(draft is not None)

        editor.action(prepare_caption, load, close=False)
        editor.entries['month'].connect('changed', invalidate)

    def assignment(self, service_id):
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

        self._month_confirmation(editor, load, 'Перевірити', 'Підтвердити вимкнення', role='danger')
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
            tariff_captions = tariff_channel_captions(self.workflows, (service_id,), form.preparation.month)
            for snapshot in required:
                stream_id = snapshot.stream.stream_id
                for channel_id, ordinal in zone_names[stream_id].items():
                    key = (stream_id, channel_id)
                    caption = tariff_captions.get(key, ordinal)
                    editor.entry(key, f'{meter_names[stream_id]} · {caption}',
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
