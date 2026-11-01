"""Shared metering management and retained automatic-month forms."""
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from application.desktop_contract import (
    ConflictError,
    MutationResult,
    RefreshTarget,
    ValidationError,
)
from application.desktop_metering_contract import (
    MeterCommitResult,
    MeteringBindingForm,
    MeteringChoice,
    MeteringScreen,
    MeteringSource,
    MeteringStreamView,
    MeterPreparation,
    SubmitMeteringBinding,
    SubmitMeteringPreparation,
    ValidatedMeterPreparation,
)
from application.desktop_support import parse_decimal
from application.metering_storage import MeteringStorage, PreparedMeterOperation
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MeterBoundary,
    MeteringError,
    calculate_monthly_consumption,
)
from core.metering_records import (
    ComponentBinding,
    Household,
    MeteringConflictError,
    MeteringStorageError,
    PreparationFacts,
    ServiceBinding,
    Supplier,
    SupplierAccount,
)


class DesktopMeteringWorkflow:
    def __init__(self, storage: MeteringStorage, clock: Callable[[], date]):
        self.storage = storage
        self.clock = clock

    @staticmethod
    def _required(value: str, label: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f'Заповніть поле «{label}»')
        return value.strip()

    @staticmethod
    def _result(transitions: bool = False) -> MutationResult:
        targets = {RefreshTarget.METERS}
        if transitions:
            targets.update((RefreshTarget.DASHBOARD, RefreshTarget.HISTORY, RefreshTarget.DETAILS))
        return MutationResult('Збережено', frozenset(targets))

    def metering_screen(self, household_id: str | None = None) -> MeteringScreen:
        households = self.storage.list_households()
        selected = household_id if any(h.household_id == household_id for h in households) else (households[0].household_id if households else None)
        suppliers = self.storage.list_suppliers()
        supplier_names = {item.supplier_id: item.name for item in suppliers}
        accounts = self.storage.list_supplier_accounts(selected) if selected else ()
        activations = {stream: (month, source) for stream, month, source in self.storage.list_activations(selected)} if selected else {}
        streams = tuple(MeteringStreamView(snapshot,
            f"Потік {number}: " + ', '.join(c.role for c in snapshot.stream.channels),
            snapshot.stream.stream_id in activations,
            activations.get(snapshot.stream.stream_id, (None, None))[0],
            activations.get(snapshot.stream.stream_id, (None, None))[1])
            for number, snapshot in enumerate(self.storage.list_streams(selected) if selected else (), 1))
        return MeteringScreen(tuple(MeteringChoice(h.household_id, h.name + (f' — {h.address}' if h.address else '')) for h in households), selected,
            tuple(MeteringChoice(s.supplier_id, s.name) for s in suppliers),
            tuple(MeteringChoice(a.supplier_account_id, f'{supplier_names[a.supplier_id]} — {a.account_number}') for a in accounts),
            tuple(MeteringChoice(c.service_key, c.title) for c in self.storage.list_catalog_choices()), streams)

    def create_metering_household(self, name: str, address: str = '') -> MutationResult:
        self.storage.create_household(Household(uuid4().hex, self._required(name, 'Назва оселі'), address.strip() or None))
        return self._result()

    def create_metering_supplier(self, name: str) -> MutationResult:
        self.storage.create_supplier(Supplier(uuid4().hex, self._required(name, 'Постачальник')))
        return self._result()

    def create_metering_account(self, household_id: str, supplier_id: str, account_number: str) -> MutationResult:
        number = self._required(account_number, 'Особовий рахунок')
        try:
            self.storage.get_household(household_id)
            self.storage.get_supplier(supplier_id)
            self.storage.create_supplier_account(SupplierAccount(uuid4().hex, household_id, supplier_id, number))
        except MeteringStorageError as error:
            raise ValidationError('Оберіть оселю та постачальника') from error
        return self._result()

    def create_metering_stream(self, household_id: str, service_key: str) -> MutationResult:
        choice = next((c for c in self.storage.list_catalog_choices() if c.service_key == service_key), None)
        if choice is None or not choice.channels:
            raise ValidationError('Оберіть послугу з каналами вимірювання')
        try:
            self.storage.get_household(household_id)
            self.storage.create_stream(MeasurementStream(uuid4().hex, household_id,
                tuple(MeasurementChannel(c.key, c.title, c.unit) for c in choice.channels)))
        except MeteringStorageError as error:
            raise ValidationError('Оберіть оселю') from error
        return self._result()

    def metering_binding_form(self, household_id: str, service_key: str) -> MeteringBindingForm:
        screen = self.metering_screen(household_id)
        if screen.household_id != household_id:
            raise ValidationError('Оберіть оселю')
        choice = next((c for c in self.storage.list_catalog_choices() if c.service_key == service_key), None)
        if choice is None:
            raise ValidationError('Оберіть послугу')
        binding = self.storage.get_service_binding(household_id, service_key)
        pinned = bool(binding and any(s.activated and any(c.stream_id == s.snapshot.stream.stream_id for c in binding.components) for s in screen.streams))
        return MeteringBindingForm(household_id, service_key, choice.title, binding, choice.components,
            tuple(MeteringSource(s.snapshot.stream.stream_id, c.channel_id, f'{s.label} / {c.role} ({c.unit})', c.unit)
                  for s in screen.streams for c in s.snapshot.stream.channels), screen.accounts, pinned)

    def submit_metering_binding(self, command: SubmitMeteringBinding) -> MutationResult:
        form = command.form
        fresh = self.metering_binding_form(form.household_id, form.service_key)
        fresh = replace(fresh, context=form.context)
        if fresh != form:
            raise ConflictError('Налаштування змінилися; відкрийте форму знову')
        if set(command.components) != {c.component_id for c in form.components}:
            raise ValidationError('Оберіть джерело для кожної складової')
        shared: dict[str, tuple[str, str]] = {}
        for component in form.components:
            source = command.components[component.component_id]
            if not any((s.stream_id, s.channel_id) == source and s.unit == component.measurement_unit for s in form.sources):
                raise ValidationError('Джерело має належати оселі й мати відповідну одиницю')
            if component.channel_key in shared and shared[component.channel_key] != source:
                raise ValidationError('Спільний канал потребує одного джерела')
            shared[component.channel_key] = source
        allowed = {a.key for a in form.accounts} | {None}
        if command.payment_account not in allowed or command.submission_account not in allowed:
            raise ValidationError('Рахунок має належати оселі')
        record = ServiceBinding(form.household_id, form.service_key, command.payment_account, command.submission_account,
            tuple(sorted((ComponentBinding(key, *source) for key, source in command.components.items()), key=lambda c: c.component_id)))
        try:
            self.storage.save_service_binding(record, expected=form.expected)
        except MeteringConflictError as error:
            raise ConflictError('Налаштування змінилися; відкрийте форму знову') from error
        except MeteringStorageError as error:
            raise ValidationError('Джерела активованого лічильника змінювати не можна') from error
        return self._result()

    def submit_metering_preparation(self, command: SubmitMeteringPreparation) -> MutationResult:
        self.commit_preparation(command.form, command.values, command.baseline_confirmed)
        return self._result(True)

    def prepare_adoption(self, household_id: str, stream_id: str, meter_present: bool) -> MeterPreparation:
        if type(meter_present) is not bool:
            raise ValidationError('Вкажіть наявність лічильника')
        return self._prepare(household_id, stream_id, 'adoption', meter_present)

    def prepare_operation(self, household_id: str, stream_id: str, action: str) -> MeterPreparation:
        if action not in ('install', 'remove'):
            raise ValidationError('Невідома дія')
        return self._prepare(household_id, stream_id, action, None)

    def _prepare(self, household_id: str, stream_id: str, action: str, presence: bool | None) -> MeterPreparation:
        try:
            facts = self.storage.load_preparation_facts(household_id, stream_id, self.clock)
            return self._form(facts, action, presence)
        except (MeteringStorageError, MeteringError) as error:
            raise ValidationError(str(error)) from error

    @staticmethod
    def _form(facts: PreparationFacts, action: str, presence: bool | None) -> MeterPreparation:
        snapshot = facts.snapshot
        episodes = snapshot.episodes
        opened = next((episode for episode in episodes if episode.closing is None), None)
        if action == 'adoption':
            if facts.activation_facts or episodes or type(presence) is not bool:
                raise ValidationError('Початкова підготовка потребує порожньої історії та відповіді про лічильник')
            relevant_present = presence
            saved = any(month == facts.previous_month for month, _, _ in facts.legacy_readings)
        else:
            if action not in ('install', 'remove') or presence is not None:
                raise ValidationError('Некоректна дія')
            if (action == 'remove' and opened is None) or (action == 'install' and opened is not None):
                raise ValidationError('Дія несумісна зі станом лічильника')
            relevant = next((e for e in episodes if e.opening.month <= facts.previous_month and
                             (e.closing is None or e.closing.month > facts.previous_month)), None)
            relevant_present = relevant is not None
            saved = relevant is not None and any(r.month == facts.previous_month and r.values for r in relevant.readings)
        closed = facts.previous_period_exists or (saved if relevant_present else bool(facts.payments))
        month = facts.calendar_month if closed else facts.previous_month
        boundaries = [b.month for e in episodes for b in (e.opening, e.closing) if b is not None]
        reading_months = [r.month for e in episodes for r in e.readings]
        if boundaries + reading_months and month < max(boundaries + reading_months):
            raise ValidationError('Місяць передує збереженій історії')
        if facts.activation_facts and month < str(facts.activation_facts[0][2]):
            raise ValidationError('Місяць передує активації')
        warning = None
        if month == facts.previous_month:
            warning = ('Збереження показників за попередній місяць спочатку перенесе дію на поточний місяць.'
                       if relevant_present else 'Встановлення вплине на показники за попередній місяць.')
        fields = snapshot.stream.channels if action != 'adoption' or presence else ()
        source_month = None
        candidates: list[ChannelValue] = []
        if action == 'adoption' and presence:
            source_month = (date.fromisoformat(month + '-01') - timedelta(days=1)).strftime('%Y-%m')
            for channel in fields:
                ids = {m.legacy_channel_id for m in facts.mappings if m.stream_id == snapshot.stream.stream_id and m.channel_id == channel.channel_id}
                values = {Decimal(raw) for saved_month, identity, raw in facts.legacy_readings if saved_month == source_month and identity in ids}
                if len(values) > 1:
                    raise ValidationError('Неузгоджені початкові показники')
                if values:
                    value = values.pop()
                    if not value.is_finite() or value < 0:
                        raise ValidationError('Некоректні збережені показники')
                    candidates.append(ChannelValue(channel.channel_id, value))
        return MeterPreparation(action, snapshot.stream.household_id, snapshot.stream.stream_id, presence,
                                month, warning, fields, source_month, tuple(candidates), bool(candidates), facts)

    def validate_preparation(self, form: MeterPreparation, values: Mapping[str, str], baseline_confirmed: bool = False) -> ValidatedMeterPreparation:
        if form.action not in ('adoption', 'install', 'remove'):
            raise ValidationError('Невідома дія')
        if ((form.action == 'adoption' and type(form.meter_present) is not bool)
                or (form.action != 'adoption' and form.meter_present is not None)):
            raise ValidationError('Некоректна відповідь про наявність лічильника')
        try:
            fresh = self._prepare(form.household_id, form.stream_id, form.action, form.meter_present)
        except ValidationError as error:
            raise ConflictError('Стан змінився; відкрийте форму знову') from error
        fresh = replace(fresh, context=form.context)
        if fresh != form:
            raise ConflictError('Стан змінився; відкрийте форму знову')
        return self._validate_values(fresh, values, baseline_confirmed)

    @staticmethod
    def _reused_candidates(form: MeterPreparation, values: tuple[ChannelValue, ...]) -> int:
        candidates = {candidate.channel_id: candidate.value for candidate in form.baseline_candidates}
        return sum(value.channel_id in candidates and value.value == candidates[value.channel_id]
                   for value in values)

    @staticmethod
    def _validate_values(fresh: MeterPreparation, values: Mapping[str, str], baseline_confirmed: bool) -> ValidatedMeterPreparation:
        if set(values) != {field.channel_id for field in fresh.fields}:
            raise ValidationError('Потрібні всі й лише визначені показники')
        parsed: list[ChannelValue] = []
        for field in fresh.fields:
            raw = values[field.channel_id]
            if not isinstance(raw, str):
                raise ValidationError('Показник має бути числом')
            value = parse_decimal(raw, field.channel_id)
            if value is None:
                raise ValidationError('Введіть показник')
            parsed.append(ChannelValue(field.channel_id, value))
        if (DesktopMeteringWorkflow._reused_candidates(fresh, tuple(parsed))
                and baseline_confirmed is not True):
            raise ValidationError('Підтвердьте початкові показники')
        if fresh.action == 'remove':
            snapshot = fresh.expected_context.snapshot
            episode = next(e for e in snapshot.episodes if e.closing is None)
            sequence = 1 + max((b.sequence for e in snapshot.episodes for b in (e.opening, e.closing)
                                if b is not None and b.month == fresh.operation_month), default=-1)
            final = {value.channel_id: value.value for value in parsed}
            for reading in episode.readings:
                if reading.month == fresh.operation_month:
                    for value in reading.values:
                        if final[value.channel_id] < value.value:
                            raise ValidationError('Кінцевий показник менший за збережений показник місяця')
            updated = replace(episode, closing=MeterBoundary(fresh.operation_month, sequence),
                              closing_values=tuple(parsed),
                              readings=tuple(reading for reading in episode.readings
                                             if reading.month != fresh.operation_month))
            try:
                calculate_monthly_consumption(snapshot.stream, tuple(updated if e == episode else e for e in snapshot.episodes), fresh.operation_month)
            except MeteringError as error:
                raise ValidationError(str(error)) from error
        return ValidatedMeterPreparation(fresh, tuple(parsed))


    def commit_preparation(self, form: MeterPreparation, values: Mapping[str, str], baseline_confirmed: bool = False) -> MeterCommitResult:
        """Revalidate the displayed form and mutate under the same write lock."""
        def decide(facts: PreparationFacts) -> PreparedMeterOperation:
            try:
                fresh = self._form(facts, form.action, form.meter_present)
            except ValidationError as error:
                raise ConflictError('Стан змінився; відкрийте форму знову') from error
            fresh = replace(fresh, context=form.context)
            if fresh != form:
                raise ConflictError('Стан змінився; відкрийте форму знову')
            validated = self._validate_values(fresh, values, baseline_confirmed)
            source = None
            if form.action == 'adoption':
                reused = self._reused_candidates(fresh, validated.values)
                source = ('absent' if not form.meter_present else
                          'confirmed_legacy' if reused == len(validated.values) else
                          'mixed_confirmed_legacy' if reused else 'manual')
            installing = form.action == 'install' or (form.action == 'adoption' and form.meter_present)
            return PreparedMeterOperation(form.action, form.meter_present, form.operation_month,
                                          validated.values, source, uuid4().hex if installing else None)

        try:
            result = self.storage.commit_preparation(form.household_id, form.stream_id, self.clock, decide)
            return MeterCommitResult(result.snapshot, result.activation_facts)
        except MeteringConflictError as error:
            raise ConflictError(str(error)) from error
        except (MeteringStorageError, MeteringError) as error:
            raise ValidationError(str(error)) from error


class DesktopHouseholdMeteringProjection:
    """Household meter navigation reads only the shared household capabilities."""
    def __init__(self, selection):
        self.selection = selection

    def screen(self, household_id=None):
        from application.desktop_metering_contract import (
            HouseholdMeteringScreen,
            HouseholdMeterService,
        )
        from core.service_presets import BUILT_IN_PRESETS

        selected = self.selection.require_context(self.selection.context)
        if household_id is not None and household_id != selected:
            raise ConflictError('Оберіть оселю через перемикач робочого простору')
        meters = self.selection.list_meters()
        streams = tuple(m.snapshot for m in meters)
        services = []
        for record in self.selection.storage.list_metering_service_configurations(selected):
            preset = None
            if record.origin == 'legacy':
                try:
                    candidate = BUILT_IN_PRESETS.get(record.service.preset_key)
                except ValueError:
                    candidate = None
                if candidate is not None and candidate.version == record.service.preset_version:
                    preset = candidate
            services.append(HouseholdMeterService(record.service, preset, record.service_type,
                record.origin, record.has_explicit_measurement))
        return HouseholdMeteringScreen(self.selection.context, selected,
            tuple(services),
            streams, tuple(MeteringSource(s.stream.stream_id, c.channel_id, f'{m.name + ": " if m.name else ""}{c.role} ({c.unit})', c.unit) for m in meters for s in (m.snapshot,) for c in s.stream.channels), meters)
