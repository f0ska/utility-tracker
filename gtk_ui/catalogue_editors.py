"""Retained GTK forms for shared tariff plans and legacy catalogue entries."""
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from application.catalogue_storage import UtilityCatalogueCommand
from application.desktop.household_contract import SharedRateEdit
from application.desktop.interfaces import DesktopCatalogueEditorWorkflows
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.service_catalogue import ProviderOffering, TariffMeasurementRole, TariffPlan
from core.service_presets import BUILT_IN_PRESETS
from gtk_ui.controls import KeyDropDown, label
from gtk_ui.form_style import (
    choice_row,
    component_count_spinner,
    entry_row,
    field_row,
    section,
)
from presentation.catalogue_feedback import catalogue_error_message


def locked_provider(group, provider_id, names):
    control = KeyDropDown()
    control.replace_choices([(provider_id, names[provider_id])] if provider_id in names else [])
    control.set_sensitive(False)
    choice_row(group, 'Постачальник', control, 'Цей постачальник більше недоступний.',
               help_text='Постачальника задано карткою, з якої відкрито форму.')
    return control


class CatalogueEditors:
    """Retained GTK forms for preset plans and older provider offerings."""

    def __init__(self, workflows: DesktopCatalogueEditorWorkflows, editor):
        self.workflows = workflows
        self.editor = editor

    def new_plan(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Новий тарифний план')
        editor.choice('preset', 'Тип послуги', [(p.key, p.title) for p in BUILT_IN_PRESETS.all()])
        editor.entry('name', 'Назва')
        editor.choice('supplier', 'Постачальник', [('', 'Не задано')] + [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.action('Створити', lambda: self.workflows.create_plan(context, editor.key('preset'), editor.text('name'), editor.key('supplier') or None))
        return editor

    def edit_plan(self, plan_id):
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

    def new_utility(self, provider_id: str):
        editor = self.editor('Новий тариф постачальника')
        provider = self._locked_provider(editor, provider_id)
        service_types = {record.service_type_id: record for record in self.workflows.list_service_types()}
        offerings = {
            item.offering_id: service_types[item.service_type_id].title
            for item in self.workflows.list_provider_offerings()
            if item.provider_id == provider_id and item.active and not service_types[item.service_type_id].archived
        } if provider.get_selected_key() == provider_id else {}
        offering = editor.choice('offering', 'Тип послуги постачальника', list(offerings.items()))
        name = editor.entry('name', 'Назва тарифу')
        effective = editor.entry('date', 'Ставки діють з РРРР-ММ-ДД', date.today().isoformat())
        count = component_count_spinner()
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
            if selected_offering not in offerings:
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


    def new_provider(self):
        editor = self.editor('Новий постачальник')
        editor.entry('name', 'Назва')
        editor.action('Створити постачальника', lambda: self.workflows.create_provider(editor.text('name')))
        return editor

    def _locked_provider(self, editor, provider_id):
        names = {record.supplier_id: record.name for record in self.workflows.list_suppliers()}
        return locked_provider(editor.box, provider_id, names)

    def offering(self, provider_id: str):
        editor = self.editor('Послуга постачальника')
        provider = self._locked_provider(editor, provider_id)
        service_types = self.workflows.list_service_types()
        editor.choice('type', 'Тип послуги', [(record.service_type_id, record.title) for record in service_types if not record.archived])
        offering_id = uuid4().hex

        def confirm():
            try:
                if provider.get_selected_key() != provider_id:
                    raise ValueError('Цей постачальник більше недоступний.')
                command = UtilityCatalogueCommand(
                    'create_offering', ProviderOffering(offering_id, provider_id, editor.key('type')),
                )
                form = self.workflows.catalogue_form(command)
                self.workflows.submit_catalogue(form)
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                raise ValueError(catalogue_error_message(error)) from error

        editor.action('Підтвердити послугу постачальника', confirm)
        return editor
