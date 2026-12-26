"""Dated changes of a connected service: meters, account, activity and its end."""
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from typing import Protocol

from application.desktop.household_contract import HouseholdActivityForm
from application.desktop.household_workflow import kyiv_clock
from application.desktop.interfaces import DesktopWorkflows
from core.households import (
    HouseholdContext,
    HouseholdService,
    MeasurementBinding,
    ResolvedService,
    physical_binding_operation,
)
from core.metering import ChannelValue
from presentation.household_display import distinct_labels
from presentation.views import CLOSE_CAPTION, Command, CommandRole, Editor

from .account_labels import account_labels, supplier_account_labels
from .meter_labels import meter_captions, tariff_channel_captions
from .readings import reading
from .terminal import terminal_editor

NO_METERS = 'Немає сумісних лічильників.'


class OpenEditor(Protocol):
    """Creates a form of the services page."""

    def __call__(self, title: str, *, dismiss: str | None = None, over: Editor | None = None) -> Editor: ...


def require_service(workflows: DesktopWorkflows, context: HouseholdContext, service: HouseholdService) -> None:
    workflows.validate_context(context)
    if service not in workflows.list_services():
        raise ValueError('Послуга змінилася. Оновіть список і відкрийте форму знову.')


def resolve_captured(
    workflows: DesktopWorkflows, context: HouseholdContext, service: HouseholdService, month: str,
) -> ResolvedService:
    """Resolve a service in a month while it is the one a form was opened for."""
    require_service(workflows, context, service)
    resolved = workflows.resolve_service(service.service_id, month)
    if resolved.service != service:
        raise ValueError('Послуга змінилася. Оновіть список і відкрийте форму знову.')
    return resolved


def _month_confirmation(
    editor: Editor, prepare: Callable[[], Callable[[], object] | None], prepare_caption: str, confirm_caption: str, *,
    role: CommandRole | None = None,
) -> None:
    """Confirm what prepare returned for the typed month; an edited month asks to prepare again."""
    active: Callable[[], object] | None = None
    confirm: Command | None = None

    def invalidate() -> None:
        nonlocal active, confirm
        active = None
        if confirm is not None:
            confirm.set_enabled(False)
            confirm.remove()
            confirm = None

    def load() -> None:
        nonlocal active, confirm
        invalidate()
        draft = prepare()

        def submit() -> None:
            if not editor.is_open:
                return
            if draft is None or active is not draft:
                raise ValueError('Перевірте вказаний місяць і підтвердьте його знову.')
            draft()

        active = draft
        command: Command = editor.action(confirm_caption, submit, role=role)
        command.set_enabled(draft is not None)
        confirm = command

    editor.action(prepare_caption, load, close=False)
    editor.watch('month', invalidate)


class ServiceChanges:
    def __init__(self, workflows: DesktopWorkflows, open_editor: OpenEditor):
        self.workflows = workflows
        self._open_editor = open_editor

    def meter_bindings(self, context: HouseholdContext, service: HouseholdService, month: str) -> Editor:
        workflows = self.workflows
        require_service(workflows, context, service)
        editor = self._open_editor('Прив’язка лічильників', dismiss=CLOSE_CAPTION)
        editor.entry('month', 'Місяць набуття чинності РРРР-ММ', month)
        fields = editor.body.add_section(rhythm='groups')
        drafts: dict[str, dict[tuple[tuple[str, ...], str], bool]] = {}
        shown: list[tuple[tuple[str, ...], str]] = []

        def load() -> Callable[[], object] | None:
            require_service(workflows, context, service)
            form = workflows.meter_binding_form(context, service.service_id, editor.text('month'))
            draft = drafts.setdefault(form.month, {})
            for key in shown:
                editor.take(key)
            shown.clear()
            fields.clear()
            current = {binding.component_key: binding for binding in form.bindings}
            components = {component.component_key: component for component in form.components}
            initial: dict[tuple[tuple[str, ...], str], bool] = {}
            if not form.groups:
                fields.add_notice(NO_METERS)
            for group in form.groups:
                area = fields.add_section(' · '.join(components[key].title for key in group.component_keys))
                unavailable = any(
                    key in current and not set(current[key].sources) <= {
                        choice.sources[index] for choice in group.choices
                    } for index, key in enumerate(group.component_keys)
                )
                if not group.choices:
                    area.add_notice(NO_METERS)
                elif unavailable:
                    area.add_notice('Вибір нових лічильників замінить попередню прив’язку, '
                                    'що містить недоступні лічильники.')
                captions = distinct_labels([
                    (choice.installation_id,
                     'Лічильник' if choice.caption in ('', choice.sources[0].stream_id) else choice.caption)
                    for choice in group.choices
                ])
                units = ', '.join(dict.fromkeys(components[key].unit for key in group.component_keys))
                for choice in group.choices:
                    key = (group.component_keys, choice.installation_id)
                    initial[key] = all(
                        component in current and source in current[component].sources
                        for component, source in zip(group.component_keys, choice.sources, strict=True)
                    )
                    editor.check(key, f'{captions[choice.installation_id]} ({units})',
                                 draft.get(key, initial[key]), area=area)
                    editor.watch(key, lambda key=key: draft.update({key: editor.checked(key)}))
                    shown.append(key)

            def submit() -> None:
                require_service(workflows, context, service)
                bindings = []
                for group in form.groups:
                    keys = [(group.component_keys, choice.installation_id) for choice in group.choices]
                    if all(editor.checked(key) == initial[key] for key in keys):
                        continue
                    selected = [choice.sources for key, choice in zip(keys, group.choices, strict=True)
                                if editor.checked(key)]
                    if not selected:
                        raise ValueError('Оберіть лічильник для кожної групи.')
                    for component, sources in zip(group.component_keys, zip(*selected, strict=True), strict=True):
                        bindings.append(MeasurementBinding(
                            service.service_id, component, components[component].role_key, form.month, sources,
                            physical_binding_operation(sources, form.bindings),
                        ))
                workflows.submit_meter_bindings(form, tuple(bindings))

            return submit if any(group.choices for group in form.groups) else None

        _month_confirmation(editor, load, 'Завантажити місяць', 'Зберегти прив’язки')
        return editor

    def cessation(self, context: HouseholdContext, service: HouseholdService, first_inactive: str = '') -> Editor:
        """End a service; metered supply needs the final readings of its last day."""
        workflows = self.workflows
        require_service(workflows, context, service)
        history, _ = workflows.service_histories(service.service_id)
        last_day = date.fromisoformat(first_inactive + '-01') - timedelta(days=1) if first_inactive else None
        month = last_day.isoformat()[:7] if last_day else kyiv_clock().strftime('%Y-%m')
        assignment = next((row for row in reversed(history) if row.effective_month <= month), None)
        if assignment is not None and assignment.billing_method == 'metered':
            return terminal_editor(
                workflows, lambda title: self._open_editor(title, dismiss='Скасувати'), context, service.service_id,
                initial_date=last_day, revalidate=lambda: require_service(workflows, context, service),
            )
        editor = self._open_editor('Припинити послугу')
        editor.body.add_text(service.title)
        editor.entry('month', 'Перший неактивний місяць РРРР-ММ', first_inactive)
        summary = editor.body.add_text('')
        approved: HouseholdActivityForm | None = None

        def invalidate() -> None:
            nonlocal approved
            approved = None
            summary.set_text('')
            confirm.set_enabled(False)

        def preview() -> None:
            nonlocal approved
            invalidate()
            cutoff = editor.text('month').strip()
            resolve_captured(workflows, context, service, cutoff)
            form = workflows.activity_form(service.service_id, cutoff, active=False)
            if form.context != context or form.expected_revision != service.revision:
                raise ValueError('Послуга змінилася. Відкрийте форму знову.')
            _, activity = workflows.service_histories(service.service_id)
            resume = min((item.effective_month for item in activity
                          if item.active and item.effective_month > cutoff), default=None)
            require_service(workflows, context, service)
            text = f'«{service.title}» неактивна з {cutoff}.'
            if resume is not None:
                text += f' Заплановане відновлення з {resume} збережеться.'
            summary.set_text(text)
            approved = form
            confirm.set_enabled(True)

        def submit() -> None:
            if not editor.is_open:
                return
            require_service(workflows, context, service)
            if approved is None or approved.effective_month != editor.text('month').strip():
                raise ValueError('Перевірте перший неактивний місяць і підтвердьте його.')
            workflows.submit_activity(approved)

        editor.action('Перевірити', preview, close=False)
        confirm = editor.action('Підтвердити припинення', submit, role='danger')
        confirm.set_enabled(False)
        editor.watch('month', invalidate)
        return editor

    def _require_context(self, context: HouseholdContext) -> None:
        if context != self.workflows.context:
            raise ValueError('Робочий простір змінився; відкрийте форму знову')

    def assignment(self, context: HouseholdContext, service_id: str) -> Editor:
        workflows = self.workflows
        editor = self._open_editor('Призначення з місяця')
        editor.entry('month', 'Місяць РРРР-ММ', kyiv_clock().strftime('%Y-%m'))
        chosen: dict[str, str] = {}
        loaded = False

        def load() -> Callable[[], object]:
            nonlocal loaded
            self._require_context(context)
            form = workflows.assignment_form(service_id, editor.text('month'))
            offered = (
                ('account', 'Рахунок оплати', account_labels(workflows, workflows.list_accounts()), form.account_id),
                ('plan', 'План', distinct_labels([(p.plan_id, p.name) for p in workflows.list_plans()]),
                 form.plan_id),
                ('submission', 'Рахунок подання', {'': 'Не задано', **supplier_account_labels(workflows)},
                 form.submission_supplier_account_id or ''),
            )
            for key, caption, items, selected in offered:
                if not loaded:
                    editor.choice(key, caption, items.items(), selected)
                    editor.watch(key, lambda key=key: chosen.update({key: editor.selected(key)}))
                elif chosen.get(key) in items:
                    editor.replace_choices(key, items.items(), chosen[key])
                else:
                    chosen.pop(key, None)
                    editor.replace_choices(key, items.items(), selected)
            loaded = True
            return lambda: workflows.submit_assignment(replace(
                form, account_id=editor.key('account'), plan_id=editor.key('plan'),
                submission_supplier_account_id=editor.key('submission') or None,
            ))

        _month_confirmation(editor, load, 'Завантажити місяць', 'Зберегти призначення')
        return editor

    def disconnection(self, context: HouseholdContext, service_id: str) -> Editor:
        workflows = self.workflows
        editor = self._open_editor('Вимкнути послугу')
        editor.entry('month', 'Останній активний місяць РРРР-ММ')
        summary = editor.body.add_text('')
        editor.watch('month', lambda: summary.set_text(''))

        def load() -> Callable[[], object]:
            summary.set_text('')
            self._require_context(context)
            form = workflows.disconnection_form(service_id, editor.text('month'))
            summary.set_text(f'Неактивна з {form.effective_month}')
            return lambda: workflows.submit_activity(form)

        _month_confirmation(editor, load, 'Перевірити', 'Підтвердити вимкнення', role='danger')
        return editor

    def resumption(self, context: HouseholdContext, service_id: str) -> Editor:
        workflows = self.workflows
        editor = self._open_editor('Відновлення послуги')
        editor.entry('month', 'Місяць відновлення РРРР-ММ')
        openings = editor.body.add_section()
        openings.set_visible(False)
        shown: list[tuple[str, str]] = []
        draft: dict[tuple[str, str], str] = {}

        def load() -> Callable[[], object]:
            self._require_context(context)
            form = workflows.resume_form(service_id, editor.text('month'))
            required = tuple(item for item in form.preparation.streams
                             if item.stream.stream_id in form.preparation.required_opening_stream_ids)
            for key in shown:
                draft[key] = editor.take(key)
            shown.clear()
            openings.clear()
            openings.set_visible(True)
            meters, zones = meter_captions(workflows.metering_screen(), workflows.meter_installations(context))
            registers = tariff_channel_captions(workflows, (service_id,), form.preparation.month)
            for item in required:
                stream_id = item.stream.stream_id
                for channel_id, zone in zones[stream_id].items():
                    key = (stream_id, channel_id)
                    editor.entry(key, f'{meters[stream_id]} · {registers.get(key, zone)}', draft.get(key, ''),
                                 area=openings)
                    shown.append(key)

            def submit() -> None:
                workflows.submit_resume(form, tuple(
                    (item.stream.stream_id, tuple(
                        ChannelValue(channel.channel_id, reading(editor, (item.stream.stream_id, channel.channel_id)))
                        for channel in item.stream.channels
                    )) for item in required
                ))

            return submit

        _month_confirmation(editor, load, 'Підготувати початкові показники', 'Відновити')
        return editor

    def history(self, _context: HouseholdContext, service_id: str) -> Editor:
        workflows = self.workflows
        assignments, activities = workflows.service_histories(service_id)
        editor = self._open_editor('Історія послуги')
        accounts = account_labels(workflows, workflows.list_accounts())
        names = {plan.plan_id: plan.name for plan in workflows.list_plans()}
        names.update((plan.plan_id, plan.name) for plan in workflows.list_service_tariff_plans())
        plans = distinct_labels(list(names.items()))
        submissions = supplier_account_labels(workflows)
        area = editor.body
        area.add_heading('Призначення')
        if assignments:
            area.add_table(
                ('З місяця', 'Платіжний рахунок', 'Тариф', 'Рахунок подання показників'),
                [(row.effective_month, accounts.get(row.account_id, 'Рахунок недоступний'),
                  plans.get(row.plan_id or '', 'Не задано'),
                  submissions.get(row.submission_supplier_account_id or '', 'Не задано')) for row in assignments],
                expanding_columns=(1, 2, 3),
            )
        else:
            area.add_text('Призначень ще немає')
        area.add_heading('Активність')
        if activities:
            area.add_table(
                ('З місяця', 'Стан'),
                [(row.effective_month, 'Активна' if row.active else 'Неактивна') for row in activities],
                expanding_columns=(1,),
            )
        else:
            area.add_text('Змін активності ще немає')
        return editor
