"""Native household configuration controls over the shared desktop seam."""
# pyright: reportMissingImports=false
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from gi.repository import Gtk

from application.desktop_contract import SubmitHouseholdFinancial
from application.desktop_household_contract import SharedRateEdit
from application.desktop_interfaces import DesktopWorkflows
from application.desktop_metering_contract import HouseholdMeteringScreen
from application.household_storage import (
    ProviderAvailabilityNotice,
    ServiceChange,
    ServiceSetup,
    UtilityCatalogueCommand,
)
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdArchiveError,
    HouseholdComponentBinding,
    HouseholdError,
    validate_month,
)
from core.metering import ChannelValue, MeasurementChannel
from core.period_workflow import NamedValue
from core.service_presets import BUILT_IN_PRESETS
from core.utility_configuration import (
    MeasurementBinding,
    MeterCapability,
    ProviderOffering,
    TariffMeasurementRole,
    TariffPlan,
)
from presentation.catalogue_feedback import catalogue_error_message
from presentation.household_display import (
    channel_labels,
    distinct_labels,
    episode_history,
    household_meter_captions,
    tariff_schedule,
)
from ui.dialogs import ModalWindow
from ui.form_style import (
    FormPage,
    actions,
    choice,
    choice_row,
    entry_row,
    feedback,
    field_row,
    heading_row,
    padded,
    section,
    show_error,
)
from ui.metering import KeyDropDown, button, label


def household_mode(workflows) -> bool:
    context = getattr(workflows, 'context', None)
    return context is not None and context.workspace_kind == 'household'


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


class HouseholdEditor:
    """Retained forms own their commands even if the shell selection changes."""
    def __init__(self, title: str, on_success: Callable[[], None], parent=None):
        self.window = ModalWindow(title=title, transient_for=parent)
        getattr(self.window, 'set_default_size')(620, 500)
        self.page = FormPage(title, modal=True)
        self.window.set_child(self.page.widget)
        self.box = self.page.body
        self.entries = {}
        self.choices = {}
        self.error = feedback()
        self.box.append(self.error)
        fields = self.page.add_section()
        self.box = fields
        self.on_success = on_success
        self.save = None
        self.actions = self.page.add_actions()
        button(self.actions, "Закрити", self.window.destroy)

    def entry(self, key, caption, initial: object = '', *, group=None):
        entry = entry_row(self.box if group is None else group, caption, initial)
        self.entries[key] = entry
        return entry

    def choice(self, key, caption, items, selected=None, *, group=None):
        control = KeyDropDown()
        control.replace_choices(items, selected)
        choice_row(self.box if group is None else group, caption, control,
                   f'Немає доступних варіантів: {caption.lower()}')
        self.choices[key] = control
        return control

    def text(self, key):
        return self.entries[key].get_text()

    def key(self, key):
        value = self.choices[key].get_selected_key()
        if value is None:
            raise ValueError('Спочатку додайте необхідні дані для вибору')
        return value

    def action(self, caption, callback, *, close=True, style=None):
        def submit():
            try:
                callback()
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                show_error(self.error, str(error) or 'Оберіть необхідні дані перед продовженням')
                return
            self.error.set_text('')
            if close:
                self.on_success()
                self.window.destroy()
        control = button(self.actions, caption, submit, style or ('btn-primary' if close else 'btn-secondary'))
        self.save = control
        return control


class _OpenContent(Gtk.Box):
    """Only visible page feedback or identity participates in page spacing."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._visibility_handlers = {}
        self.set_visible(False)

    def _sync_visibility(self, *_args):
        child = self.get_first_child()
        visible = False
        while child is not None:
            visible = visible or child.get_visible()
            child = child.get_next_sibling()
        self.set_visible(visible)

    def append(self, child):
        super().append(child)
        self._visibility_handlers[child] = child.connect('notify::visible', self._sync_visibility)
        self._sync_visibility()

    def remove(self, child):
        child.disconnect(self._visibility_handlers.pop(child))
        super().remove(child)
        self._sync_visibility()


class HouseholdPage:
    def __init__(self, workflows: DesktopWorkflows, on_success: Callable[[], None], *, scrollable=True):
        self.workflows = workflows
        self.on_success = on_success
        self.box = padded(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 24 if scrollable else 0)
        if scrollable:
            self.widget = Gtk.ScrolledWindow()
            self.widget.set_child(self.box)
        else:
            self.widget = self.box
        self.box.set_spacing(24 if scrollable else 10)
        self.dialogs = []
        self.controls = {}

    def editor(self, title):
        editor = HouseholdEditor(title, self.changed)
        root = self.box.get_root()
        if isinstance(root, Gtk.Window):
            getattr(editor.window, 'set_transient_for')(root)
        self.dialogs.append(editor)
        return editor

    def changed(self):
        self.refresh()
        self.on_success()

    def add(self, key, caption, callback, *, style='btn-secondary'):
        def invoke():
            try:
                editor = callback()
                self.error.set_text('')
                if editor is not None:
                    editor.window.present()
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                show_error(self.error, str(error) or 'Оберіть необхідні дані перед продовженням')
        container = self.content
        if container not in self._action_areas:
            area = actions()
            if isinstance(container, Gtk.Box):
                area.set_margin_top(0)
            container.append(area)
            self._action_areas[container] = area
        self.controls[key] = button(self._action_areas[container], caption, invoke, style)

    def start(self, title):
        clear(self.box)
        self.controls = {}
        self._action_areas = {}
        heading = label(title)
        heading.add_css_class('settings-section-title')
        self.content = _OpenContent()
        self._header_commands = actions()
        self._header_commands.inline = True
        self.box.append(heading_row(heading, self._header_commands))
        self._action_areas[self.content] = self._header_commands
        self.box.append(self.content)
        self.error = feedback()
        self.content.append(self.error)

    def refresh(self):
        self.start('Оселя')


class GtkHouseholdShell(HouseholdPage):
    MANAGEMENT = object()
    _SEPARATOR = object()
    _PROMPT = object()

    def __init__(
        self, workflows: DesktopWorkflows, on_success: Callable[[], None],
        *, open_management: Callable[[], None] | None = None,
        open_create: Callable[[], None] | None = None,
        allow_legacy: bool = True,
    ):
        super().__init__(workflows, on_success, scrollable=False)
        self.open_management = open_management
        self.open_create = open_create
        self.allow_legacy = allow_legacy
        self.box.add_css_class('household-shell')
        self.box.set_vexpand(False)
        self.box.set_valign(Gtk.Align.START)

    def refresh(self, *, managing=False, on_management_page=False):
        clear(self.box)
        self.controls = {}
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        separator.set_margin_top(8)
        separator.set_margin_bottom(8)
        self.box.append(separator)
        self.error = feedback()
        self.box.append(self.error)
        if not self.workflows.list_household_management():
            self.selector = None
            if self.open_create is not None:
                add = button(self.box, 'Додати оселю', self.open_create, 'btn-primary')
                add.set_halign(Gtk.Align.FILL)
                self.controls['new'] = add
            return

        self.selector = KeyDropDown()
        self.selector.add_css_class('workspace-selector')
        context = self.workflows.context
        items: list[tuple[object, str]] = [('', 'Попередній облік')] if self.allow_legacy else []
        items.extend((h.household_id, h.name) for h in self.workflows.list_households())
        if items:
            items.append((self._SEPARATOR, ''))
        items.append((self.MANAGEMENT, 'Керування оселями'))
        show_prompt = managing and not on_management_page
        if show_prompt:
            items.insert(0, (self._PROMPT, 'Оберіть оселю'))
        selected = context.household_id or '' if context else ''
        if managing:
            selected = self._PROMPT if show_prompt else self.MANAGEMENT
        self.selector.replace_choices(items, selected)
        if not self.allow_legacy and selected == '':
            self.selector.set_selected(Gtk.INVALID_LIST_POSITION)
        self._selected = self.selector.get_selected_key()
        factory = Gtk.SignalListItemFactory()
        factory.connect('bind', self._bind_list_item, show_prompt)
        self.selector.set_list_factory(factory)
        self.box.append(choice(self.selector, 'Немає осель'))
        self.selector.connect('notify::selected', self.select)

    @staticmethod
    def _bind_list_item(_factory, item, show_prompt):
        caption = item.get_item().get_string()
        actionable = bool(caption) and not (show_prompt and item.get_position() == 0)
        item.set_selectable(actionable)
        item.set_activatable(actionable)
        item.set_child(label(caption) if caption else Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

    def select(self, selector, _property):
        if selector is not self.selector:
            return
        selected = selector.get_selected_key()
        if selected == self._selected:
            return
        if selected in (self._SEPARATOR, self._PROMPT, None):
            if self._selected is None:
                selector.set_selected(Gtk.INVALID_LIST_POSITION)
            else:
                selector.set_selected_key(self._selected)
            return
        try:
            if selected is self.MANAGEMENT:
                if self.open_management is not None:
                    self.open_management()
                return
            if selected:
                self.workflows.select_household(selected)
            else:
                self.workflows.select_legacy()
        except HouseholdError as error:
            selector.set_selected_key(self._selected)
            show_error(self.error, str(error))
            return
        self.on_success()


def add_household_editor(editor, submit):
    editor.entry('name', 'Назва оселі')
    editor.entry('address', 'Адреса (необов’язково)')
    editor.action('Додати оселю', lambda: submit(editor.text('name'), editor.text('address')))
    return editor


class GtkHouseholdManagement(HouseholdPage):
    def __init__(
        self, workflows: DesktopWorkflows, on_success: Callable[[], None], *,
        open_final_period: Callable[[str, str], None] | None = None,
    ):
        super().__init__(workflows, on_success, scrollable=False)
        self.open_final_period = open_final_period
        page = FormPage('')
        self.box = page.body
        self.box.set_spacing(24)
        self.widget = page.widget

    def refresh(self):
        self.start('Керування оселями')
        context = self.workflows.context
        self.add('new', 'Додати оселю', lambda: self.new(context), style='btn-primary')
        records = self.workflows.list_household_management()
        if not records:
            self.content.append(label('Осель ще немає.'))
        for household in records:
            self.content = section(household.name, card=True)
            self.box.append(self.content)
            self.content.append(label('Архівна оселя' if household.archived else 'Активна оселя'))
            if household.address:
                self.content.append(label(household.address))
            if household.archived:
                self.add((household.household_id, 'restore'), 'Відновити', lambda row=household: self.restore(context, row))
            else:
                self.add((household.household_id, 'archive'), 'Архівувати', lambda row=household: self.archive(context, row))
            self.add((household.household_id, 'delete'), 'Видалити', lambda row=household: self.delete(context, row), style='btn-danger')

    def new(self, context):
        return add_household_editor(
            self.editor('Нова оселя'),
            lambda name, address: self.workflows.create_household(context, name, address.strip() or None),
        )

    def archive(self, context, household):
        editor = self.editor('Архівувати оселю')
        editor.box.append(label(f'«{household.name}» зникне з перемикача осель. Її записи збережуться.'))
        pending = None

        def navigate():
            if not editor.window.get_visible() or pending is None or self.open_final_period is None:
                return
            self.workflows.validate_archive_final_reading(context, pending)
            self.open_final_period(pending.household_id, pending.month)
            editor.window.destroy()

        readings = editor.action('Відкрити показники', navigate, close=False)
        readings.set_visible(False)

        def submit():
            nonlocal pending
            if not editor.window.get_visible():
                return
            pending = None
            readings.set_visible(False)
            try:
                self.workflows.archive_household(context, household.household_id)
            except HouseholdArchiveError as error:
                if error.household_id == household.household_id and error.pending is not None and error.pending.actionable:
                    pending = error.pending
                    readings.set_label(f'Відкрити показники за {pending.month}')
                    readings.set_visible(self.open_final_period is not None)
                destination = 'Відкрийте розділ «Лічильники» або введіть кінцеві показники.' if error.final_month else (
                    'Відкрийте розділ «Послуги» цієї оселі.'
                )
                raise ValueError(f'{error}. {destination}') from error

        editor.action('Архівувати', submit, style='btn-warning')
        return editor

    def restore(self, context, household):
        self.workflows.restore_household(context, household.household_id)
        self.changed()

    def delete(self, context, household):
        editor = self.editor('Видалити оселю')
        editor.box.append(label(f'Назавжди видалити «{household.name}»? Видалити можна лише оселю без пов’язаних записів.'))
        editor.action('Видалити', lambda: self.workflows.delete_household(context, household.household_id, confirmed=True), style='btn-danger')
        return editor


def meter_captions(screen):
    names = {
        meter.snapshot.stream.stream_id: meter.name for meter in screen.meters
        if meter.origin == 'explicit' or meter.name != meter.snapshot.stream.stream_id
    }
    return household_meter_captions(screen.streams, names), {
        snapshot.stream.stream_id: channel_labels(snapshot.stream, named=snapshot.stream.stream_id in names)
        for snapshot in screen.streams
    }


class GtkHouseholdServices(HouseholdPage):
    def __init__(self, workflows, on_success, *, allow_presets=True):
        super().__init__(workflows, on_success)
        self.allow_presets = allow_presets

    def refresh(self):
        self.start('Послуги оселі')
        if not household_mode(self.workflows):
            self.content.append(label('Оберіть оселю'))
            return
        context = self.workflows.context
        services = self.workflows.list_services()
        self.add('catalogue' if self.allow_presets else 'new', 'Додати послугу', self.connect_catalogue)
        if self.allow_presets:
            self.add('new', 'Додати послугу за шаблоном', self.new)
        if not services:
            self.content.append(label('Підключень немає. Спільні послуги налаштовуються в розділі «Послуги й тарифи».'))
        presets = {(preset.key, preset.version) for preset in BUILT_IN_PRESETS.all()}
        for service in services:
            self.content = section(service.title, card=True)
            self.box.append(self.content)
            preset_service = (self.allow_presets and service.catalog_service_id is None
                              and (service.preset_key, service.preset_version) in presets)
            canonical = service.catalog_service_id is not None
            if canonical:
                self.add((service.service_id, 'switch'), 'Змінити постачальника',
                         lambda s=service: self._catalogue_editor(context, s))
                self.add((service.service_id, 'cease'), 'Припинити послугу',
                         lambda s=service: self._cease(context, s), style='btn-danger')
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
                self.add((service.service_id, action), caption, lambda s=service, c=callback: c(s.service_id))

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


class GtkHouseholdAccounts(HouseholdPage):
    def refresh(self):
        self.start('Рахунки оселі, включно з попередніми')
        self.add('supplier', 'Новий постачальник', self.supplier)
        self.add('supplier_account', 'Новий особовий рахунок', self.supplier_account)
        self.add('account', 'Новий фінансовий рахунок', self.account)
        for account in self.workflows.list_accounts():
            settlement = self.workflows.account_settlement(account.account_id)
            self.content = section(account.title, card=True)
            self.box.append(self.content)
            self.content.append(label(f'Баланс: {settlement.balance}'))
            self.add(account.account_id, 'Платежі та коригування', lambda a=account: self.finance(a.account_id))

    def supplier(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Постачальник')
        editor.entry('name', 'Назва')
        editor.action('Створити', lambda: self.workflows.create_supplier(context, editor.text('name')))
        return editor

    def supplier_account(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Особовий рахунок постачальника')
        editor.choice('supplier', 'Постачальник', [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.entry('number', 'Номер')
        editor.action('Створити', lambda: self.workflows.create_supplier_account(context, editor.key('supplier'), editor.text('number')))
        return editor

    def account(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Фінансовий рахунок')
        editor.entry('title', 'Назва')
        editor.choice('supplier_account', 'Особовий рахунок', [('', 'Не задано')] + [(a.supplier_account_id, a.account_number) for a in self.workflows.list_supplier_accounts()])
        editor.action('Створити', lambda: self.workflows.create_account(context, editor.text('title'), editor.key('supplier_account') or None))
        return editor

    def finance(self, account_id):
        editor = self.editor('Платежі попереднього / поточного рахунку')
        context = self.workflows.context
        assert context is not None
        editor.entry('month', 'Місяць РРРР-ММ', date.today().strftime('%Y-%m'))
        def load():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.financial_form(editor.text('month'), account_id=account_id)
            editor.entry('amount', 'Сума')
            editor.entry('date', 'Дата платежу РРРР-ММ-ДД', date.today().isoformat())
            editor.entry('reason', 'Причина коригування / скасування')
            editor.action('Оплатити рахунок', lambda: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal(editor.text('amount')), paid_date=editor.text('date'))))
            editor.action('Скоригувати баланс (знак суми визначає напрям)', lambda: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal(editor.text('amount')), reason=editor.text('reason'))))
            for action, facts in (('reverse_payment', self.workflows.account_payments(context, account_id)), ('reverse_adjustment', self.workflows.account_adjustments(context, account_id))):
                for fact in facts:
                    editor.box.append(label(f'{fact.month}: {fact.amount} · {fact.fact_id} · {fact.reason or ""}'))
                    editor.action(f'Скасувати {fact.fact_id}', lambda f=fact, a=action: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'reverse_payment' if a == 'reverse_payment' else 'reverse_adjustment', fact_id=f.fact_id, reason=editor.text('reason'))), style='btn-danger')
        editor.action('Завантажити історію та форму', load, close=False)
        return editor


class GtkHouseholdTariffs(HouseholdPage):
    def refresh(self):
        self.start('Спільні тарифні плани')
        self.add('new', 'Новий план', self.new)
        for plan in self.workflows.list_plans():
            # Only preset plans store their channel definitions as a JSON object.
            if not plan.structure_signature.startswith('{'):
                continue
            self.content = section(plan.name, card=True)
            self.box.append(self.content)
            self.content.append(label(tariff_schedule(plan)))
            self.add(plan.plan_id, 'Редагувати / копіювати', lambda p=plan: self.edit(p.plan_id))

    def new(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Новий тарифний план')
        editor.choice('preset', 'Тип послуги', [(p.key, p.title) for p in BUILT_IN_PRESETS.all()])
        editor.entry('name', 'Назва')
        editor.choice('supplier', 'Постачальник', [('', 'Не задано')] + [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.action('Створити', lambda: self.workflows.create_plan(context, editor.key('preset'), editor.text('name'), editor.key('supplier') or None))
        return editor

    def edit(self, plan_id):
        form = self.workflows.plan_form(plan_id)
        editor = self.editor(form.plan.name)
        editor.entry('name', 'Назва копії', form.plan.name + ' (копія)')
        editor.action('Копіювати план', lambda: self.workflows.copy_plan(form, editor.text('name')))
        editor.entry('effective_date', 'Ставки діють з РРРР-ММ-ДД', date.today().isoformat())
        for component in form.plan.components:
            editor.box.append(label(component.title + ': ' + '; '.join(f'{r.effective_from}: {r.value}' for r in component.rates)))
            editor.entry(component.key, f'Нова ставка: {component.title}')
        def preview():
            edits = tuple(SharedRateEdit(c.key, editor.text('effective_date'), Decimal(editor.text(c.key)) if editor.text(c.key) else None) for c in form.plan.components)
            result = self.workflows.preview_plan(form, edits)
            editor.box.append(label(f'Поточний місяць: {result.trusted_month}'))
            for attached in result.attached:
                editor.box.append(label(' · '.join(attached)))
            editor.box.append(label('Нарахування для явної корекції:'))
            for eligible in result.eligible:
                editor.box.append(label(' · '.join(eligible)))
            editor.action('Лише зберегти ставки', lambda: self.workflows.confirm_plan(result, False))
            editor.action('Скоригувати всі показані нарахування', lambda: self.workflows.confirm_plan(result, True))
            editor.action('Скасувати попередній перегляд', lambda: self.workflows.cancel_plan(result), style='btn-secondary')
        editor.action('Попередній перегляд', preview, close=False)
        return editor

    def new_utility(self):
        editor = self.editor('Новий тариф постачальника')
        providers = {p.supplier_id: p.name for p in self.workflows.list_suppliers()}
        types = {t.service_type_id: t for t in self.workflows.list_service_types()}
        offerings = [o for o in self.workflows.list_provider_offerings() if o.active and not types[o.service_type_id].archived]
        offering = editor.choice('offering', 'Постачальник і тип послуги', [(o.offering_id, f'{providers[o.provider_id]} · {types[o.service_type_id].title}') for o in offerings])
        name = editor.entry('name', 'Назва тарифу')
        effective = editor.entry('date', 'Ставки діють з РРРР-ММ-ДД', date.today().isoformat())
        count = Gtk.SpinButton.new_with_range(1, 5, 1)
        scroll_guard = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll_guard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        scroll_guard.connect('scroll', lambda *_args: True)
        count.add_controller(scroll_guard)
        count.set_numeric(True)
        count.set_value(1)
        field_row(editor.box, 'Кількість окремо оцінених складових', count)
        body = section()
        editor.box.append(body)
        preview = label('')
        preview.set_visible(False)
        editor.box.append(preview)
        editor.component_count = count
        components = []
        rows = []
        editor.components = components
        identity = uuid4().hex
        prepared = None
        confirm_button = None

        def invalidate(*_args):
            nonlocal prepared
            prepared = None
            if confirm_button is not None:
                confirm_button.set_sensitive(False)
            preview.set_visible(False)

        def reconcile(*_args):
            while len(components) > count.get_value_as_int():
                components.pop()
                row = rows.pop()
                body.remove(row)
            while len(components) < count.get_value_as_int():
                i = len(components)
                row = section()
                body.append(row)
                title = entry_row(row, f'Складова {i + 1}: назва')
                kind = KeyDropDown()
                kind.replace_choices([('fixed', 'Фіксована сума'), ('quantity', 'Вказаний обсяг'), ('metered', 'За лічильником')])
                choice_row(row, 'Спосіб розрахунку', kind)
                unit_row = section()
                row.append(unit_row)
                unit = entry_row(unit_row, 'Одиниця обсягу')
                role_row = section()
                row.append(role_row)
                role = entry_row(role_row, 'Назва потрібного регістра')
                rate_row = section()
                row.append(rate_row)
                rate = entry_row(rate_row, 'Ставка, грн/місяць (порожньо — не задана)')
                rate_caption = rate.get_parent().get_first_child()
                components.append((str(i + 1), title, kind, unit, role, rate))
                rows.append(row)
                def sync(*_args, kind=kind, unit_row=unit_row, role_row=role_row, rate_caption=rate_caption):
                    selected = kind.get_selected_key()
                    unit_row.set_visible(selected != 'fixed')
                    role_row.set_visible(selected == 'metered')
                    rate_caption.set_text('Ставка, ' + ('грн/місяць' if selected == 'fixed' else 'грн за одиницю') + ' (порожньо — не задана)')
                    invalidate()
                kind.connect('notify::selected', sync)
                for control in (title, unit, role, rate):
                    control.connect('changed', invalidate)
                sync()
            invalidate()

        def command():
            selected_offering = editor.key('offering')
            if not selected_offering:
                raise ValueError('Оберіть послугу постачальника')
            if not editor.text('name').strip():
                raise ValueError('Вкажіть назву тарифу')
            raw_date = editor.text('date')
            try:
                if len(raw_date) != 10 or date.fromisoformat(raw_date).isoformat() != raw_date:
                    raise ValueError()
            except ValueError:
                raise ValueError('Вкажіть дату у форматі РРРР-ММ-ДД') from None
            definitions, roles = [], []
            for key, title, kind, unit, role, rate in components:
                selected = ChargeKind(kind.get_selected_key())
                component_title, raw_unit, raw_role, raw_rate = title.get_text(), unit.get_text(), role.get_text(), rate.get_text()
                if not component_title.strip():
                    raise ValueError(f'Складова {key}: вкажіть назву')
                if selected is not ChargeKind.FIXED and not raw_unit.strip():
                    raise ValueError(f'Складова {key}: вкажіть одиницю обсягу')
                if selected is ChargeKind.METERED and not raw_role.strip():
                    raise ValueError(f'Складова {key}: вкажіть назву потрібного регістра')
                try:
                    value = Decimal(raw_rate) if raw_rate else None
                    if value is not None and (not value.is_finite() or value < 0):
                        raise ValueError()
                except (InvalidOperation, ValueError):
                    raise ValueError(f'Складова {key}: вкажіть невід’ємну числову ставку') from None
                role_key = key if selected is ChargeKind.METERED else None
                actual_unit = '' if selected is ChargeKind.FIXED else raw_unit
                definitions.append(TariffComponentDefinition(key, component_title, selected, actual_unit, role_key, (TariffRateDefinition(raw_date, value),)))
                if role_key:
                    roles.append(TariffMeasurementRole(role_key, raw_role, actual_unit))
            return UtilityCatalogueCommand('create_plan', TariffPlan(identity, selected_offering, editor.text('name'), tuple(definitions), tuple(roles)))

        def prepare():
            nonlocal prepared
            invalidate()
            try:
                proposed = command()
                form = self.workflows.catalogue_form(proposed)
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                raise ValueError(catalogue_error_message(error)) from error
            prepared = (proposed, form)
            assert isinstance(proposed.record, TariffPlan)
            preview.set_text(proposed.record.name + '\n' + '\n'.join(f'{c.title}: {c.rates[0].value if c.rates[0].value is not None else "не задано"} грн/{c.unit or "місяць"}' for c in proposed.record.components))
            preview.set_visible(True)
            confirm_button.set_sensitive(True)

        def confirm():
            nonlocal prepared
            try:
                if prepared is None or command() != prepared[0]:
                    raise ValueError('Дані змінилися; повторіть перевірку')
                self.workflows.submit_catalogue(prepared[1])
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                invalidate()
                raise ValueError(catalogue_error_message(error)) from error

        reconcile()
        count.connect('value-changed', reconcile)
        offering.connect('notify::selected', invalidate)
        name.connect('changed', invalidate)
        effective.connect('changed', invalidate)
        editor.action('Перевірити тариф', prepare, close=False)
        confirm_button = editor.action('Підтвердити тариф', confirm)
        confirm_button.set_sensitive(False)
        return editor


class GtkHouseholdMeters(HouseholdPage):
    def __init__(self, workflows, on_success, *, allow_presets=True, open_final_period=None):
        super().__init__(workflows, on_success)
        self.allow_presets = allow_presets
        self.open_final_period = open_final_period

    def refresh(self):
        self.start('Лічильники оселі')
        screen = self.workflows.metering_screen()
        if not isinstance(screen, HouseholdMeteringScreen):
            raise ValueError('Оберіть оселю')
        self.screen = screen
        household = next(h for h in self.workflows.list_households() if h.household_id == screen.household_id)
        self.stream_labels, self.channel_labels = meter_captions(screen)
        self.content.append(label(f'Оселя: {household.name}'))
        self.add('named', 'Додати лічильник', self.new_meter)
        if self.allow_presets:
            self.content = section('Послуга та зв’язки', card=True)
            self.box.append(self.content)
            self.services = KeyDropDown()
            self.services.replace_choices([(s.service.service_id, s.service.title) for s in screen.services if s.preset is not None])
            choice_row(self.content, 'Послуга', self.services, 'Спочатку додайте послугу')
            self.add('create', 'Створити окремий потік для вибраної послуги', self.create)
            self.add('binding', 'Прив’язати складові до потоку', self.binding)
            for key in ('create', 'binding'):
                self.controls[key].set_sensitive(self.services.get_selected_key() is not None)
        self.content = section('Потік, стан та історія', card=True)
        self.box.append(self.content)
        self.streams = KeyDropDown()
        self.streams.replace_choices(list(self.stream_labels.items()), getattr(self, 'selected_stream', None))
        choice_row(self.content, 'Потік', self.streams, 'Спочатку створіть потік')
        self.state = label('')
        self.history = label('')
        self.history.set_selectable(True)
        self.content.append(self.state)
        self.content.append(self.history)
        self.streams.connect('notify::selected', lambda *_args: self.show_stream())
        self.add('install', 'Лічильник є / встановити з ручними початковими показниками', lambda: self.operation('install'))
        self.add('absent', 'Лічильника немає', self.absent)
        self.add('remove', 'Зняти лічильник', lambda: self.operation('remove'), style='btn-danger')
        self.show_stream()

    def new_meter(self):
        context = self.screen.context
        editor = self.editor('Новий лічильник')
        editor.entry('name', 'Назва лічильника')
        registers = editor.page.add_section('Регістри')
        editor.page.body.reorder_child_after(editor.actions, registers)
        count = 0

        def add_register():
            nonlocal count
            count += 1
            editor.box = registers
            editor.entry(('register', count), f'Назва регістра {count}', 'Основний' if count == 1 else '')
            editor.entry(('unit', count), f'Одиниця виміру регістра {count}')

        def save():
            self.workflows.validate_context(context)
            channels = tuple(MeasurementChannel(
                str(index), editor.text(('register', index)).strip(), editor.text(('unit', index)).strip(),
            ) for index in range(1, count + 1))
            meter = self.workflows.create_named_meter(context, editor.text('name'), channels)
            self.selected_stream = meter.snapshot.stream.stream_id

        add_register()
        editor.action('Додати регістр', add_register, close=False)
        editor.action('Зберегти лічильник', save)
        return editor

    def show_stream(self):
        self.selected_stream = self.streams.get_selected_key()
        previous_action = self.controls.pop('final-readings', None)
        if previous_action is not None:
            previous_action.get_parent().remove(previous_action)
        snapshot = next((s for s in self.screen.streams if s.stream.stream_id == self.selected_stream), None)
        self.state.set_text('')
        self.history.set_text('')
        if snapshot is None:
            for key in ('install', 'absent', 'remove'):
                self.controls[key].set_sensitive(False)
            return
        opened = any(e.closing is None for e in snapshot.episodes)
        self.state.set_text('Лічильник встановлено' if opened else 'Лічильника немає — доступні рахунок постачальника та оплата')
        self.controls['install'].set_sensitive(not opened)
        self.controls['absent'].set_sensitive(not snapshot.episodes)
        self.controls['remove'].set_sensitive(opened)
        self.history.set_text(episode_history(snapshot, labels=self.channel_labels[snapshot.stream.stream_id]))
        meter = next((m for m in self.screen.meters if m.snapshot.stream.stream_id == self.selected_stream), None)
        pending = meter.pending_final if meter is not None else None
        if pending is None or not pending.actionable or self.open_final_period is None:
            return
        rendered = self.screen

        def navigate():
            self.workflows.validate_context(rendered.context)
            if self.controls.get('final-readings') is not action:
                raise ValueError('Вибір лічильника змінився. Відкрийте розділ знову.')
            fresh = self.workflows.metering_screen(pending.household_id)
            if not isinstance(fresh, HouseholdMeteringScreen) or not any(
                m.pending_final == pending for m in fresh.meters
            ):
                raise ValueError('Стан обліку змінився. Відкрийте розділ знову.')
            self.open_final_period(pending.month)

        self.add('final-readings', f'Відкрити показники за {pending.month}', navigate)
        action = self.controls['final-readings']

    def create(self):
        if not self.allow_presets:
            raise ValueError('Налаштування підключень оселі ще недоступне')
        context = self.screen.context
        selected = next((s for s in self.screen.services if s.service.service_id == self.services.get_selected_key()), None)
        if selected is None or selected.preset is None:
            raise ValueError('Оберіть послугу зі стандартним типом')
        self.workflows.create_stream(context, tuple(MeasurementChannel(c.key, c.key, c.unit) for c in selected.preset.channels))
        self.changed()

    def absent(self):
        self.state.set_text('Лічильника немає. Потік збережено без епізоду; рахунок постачальника та оплата доступні у нарахуваннях.')

    def binding(self):
        if not self.allow_presets:
            raise ValueError('Налаштування підключень оселі ще недоступне')
        selected = next((s for s in self.screen.services if s.service.service_id == self.services.get_selected_key()), None)
        if selected is None or selected.preset is None:
            raise ValueError('Оберіть послугу зі стандартним типом')
        context = self.screen.context
        editor = self.editor('Джерела складових послуги')
        choices = {}
        for component in selected.preset.components:
            if component.channel_key is None:
                continue
            channel = next(c for c in selected.preset.channels if c.key == component.channel_key)
            sources = [(s.stream.stream_id, c.channel_id) for s in self.screen.streams for c in s.stream.channels if c.unit == channel.unit and c.role == component.channel_key]
            choices[component.key] = sources
            editor.choice(component.key, component.title, [(str(i), f'{self.stream_labels[s]} · {self.channel_labels[s][c]}') for i, (s, c) in enumerate(sources)])
        def save():
            bindings = tuple(HouseholdComponentBinding(context.household_id or '', selected.service.service_id, component, *sources[int(editor.key(component))]) for component, sources in choices.items())
            self.workflows.replace_service_bindings(context, selected.service.service_id, bindings, expected_revision=selected.service.revision)
        editor.action('Зберегти зв’язки (спільний потік лише явно)', save)
        return editor

    def operation(self, action):
        form = self.workflows.meter_form(self.streams.get_selected_key() or '', action)
        stream = form.preparation.snapshot.stream
        editor = self.editor('Встановлення' if action == 'install' else 'Зняття')
        editor.box.append(label(self.stream_labels[stream.stream_id]))
        editor.box.append(label(f'Місяць операції: {form.preparation.operation_month}'))
        for channel in stream.channels:
            editor.entry(channel.channel_id, self.channel_labels[stream.stream_id][channel.channel_id])
        editor.action('Зберегти', lambda: self.workflows.submit_meter(form, tuple(ChannelValue(c.channel_id, Decimal(editor.text(c.channel_id))) for c in form.preparation.snapshot.stream.channels)), style='btn-danger' if action == 'remove' else 'btn-primary')
        return editor


class GtkProviders(GtkHouseholdTariffs):
    def refresh(self):
        self.start('Постачальники')
        self.add('new', 'Додати постачальника', self.new)
        self.add('offering', 'Додати тип послуги постачальника', self.offering)
        self.add('tariff', 'Новий тариф постачальника', self.new_utility)
        type_records = self.workflows.list_service_types()
        types = distinct_labels([(t.service_type_id, t.title + (' (архів)' if t.archived else '')) for t in type_records])
        offerings = self.workflows.list_provider_offerings()
        providers = self.workflows.list_suppliers()
        provider_labels = distinct_labels([(p.supplier_id, p.name) for p in providers])
        plans = self.workflows.list_utility_plans()
        explicit_ids = {p.plan_id for p in plans}
        legacy_plans = self.workflows.list_plans()
        if not providers:
            self.content.append(label('Додайте постачальника, потім вкажіть типи послуг, які він надає.'))
        for provider in providers:
            self.content = section(provider_labels[provider.supplier_id], card=True)
            self.box.append(self.content)
            related = [o for o in offerings if o.provider_id == provider.supplier_id]
            self.content.append(label(', '.join(types[o.service_type_id] + (' (неактивна)' if not o.active else '') for o in related) or 'Типи послуг ще не вказані'))
            for offering in related:
                matching = [p for p in plans if p.offering_id == offering.offering_id]
                names = list(distinct_labels([(p.plan_id, p.name) for p in matching]).values())
                self.content.append(label(f'{types[offering.service_type_id]}: ' + (', '.join(names) or 'Тарифів ще немає')))
            legacy = list(distinct_labels([(p.plan_id, p.name) for p in legacy_plans if p.supplier_id == provider.supplier_id and p.plan_id not in explicit_ids]).values())
            if legacy:
                self.content.append(label('Тарифи попереднього обліку: ' + ', '.join(legacy)))

    def new(self):
        editor = self.editor('Новий постачальник')
        editor.entry('name', 'Назва')
        editor.action('Створити постачальника', lambda: self.workflows.create_provider(editor.text('name')))
        return editor

    def offering(self):
        editor = self.editor('Послуга постачальника')
        editor.choice('provider', 'Постачальник', [(p.supplier_id, p.name) for p in self.workflows.list_suppliers()])
        editor.choice('type', 'Тип послуги', [(t.service_type_id, t.title) for t in self.workflows.list_service_types() if not t.archived])
        offering_id = uuid4().hex

        def confirm():
            try:
                selected = (editor.key('provider'), editor.key('type'))
                command = UtilityCatalogueCommand('create_offering', ProviderOffering(offering_id, *selected))
                form = self.workflows.catalogue_form(command)
                self.workflows.submit_catalogue(form)
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                raise ValueError(catalogue_error_message(error)) from error

        editor.action('Підтвердити послугу постачальника', confirm)
        return editor
