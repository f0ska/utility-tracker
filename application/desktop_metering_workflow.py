"""Shared automatic-month forms, deliberately disconnected from production UI."""
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from adapters.sqlite_metering import (
    MeteringConflictError,
    PreparationFacts,
    SQLiteMetering,
)
from application.desktop_contract import ConflictError, ValidationError
from application.desktop_metering_contract import (
    MeterCommitResult,
    MeterPreparation,
    ValidatedMeterPreparation,
)
from application.desktop_support import parse_decimal
from core.metering import (
    ChannelValue,
    MeterBoundary,
    MeteringError,
    calculate_monthly_consumption,
)
from db_metering import MeteringStorageError


class DesktopMeteringWorkflow:
    def __init__(self, storage: SQLiteMetering, clock: Callable[[], date]):
        self.storage = storage
        self.clock = clock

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
        try:
            with self.storage._transaction(write=True) as conn:
                try:
                    facts = self.storage._preparation_facts(conn, form.household_id, form.stream_id, self.clock)
                    fresh = self._form(facts, form.action, form.meter_present)
                except (MeteringStorageError, MeteringError, ValidationError) as error:
                    raise ConflictError('Стан змінився; відкрийте форму знову') from error
                if fresh != form:
                    raise ConflictError('Стан змінився; відкрийте форму знову')
                validated = self._validate_values(fresh, values, baseline_confirmed)
                snapshot = facts.snapshot
                if form.action == 'adoption':
                    reused = self._reused_candidates(fresh, validated.values)
                    source = ('absent' if not form.meter_present else
                              'confirmed_legacy' if reused == len(validated.values) else
                              'mixed_confirmed_legacy' if reused else 'manual')
                    self.storage._activate(conn, facts, form.operation_month, source)
                    if not form.meter_present:
                        snapshot = replace(snapshot, revision=snapshot.revision + 1)
                        self.storage._advance(conn, snapshot)
                if form.action == 'install' or (form.action == 'adoption' and form.meter_present):
                    snapshot = self.storage._install(conn, form.stream_id, uuid4().hex, form.operation_month, validated.values, snapshot.revision)
                elif form.action == 'remove':
                    episode = next(e for e in snapshot.episodes if e.closing is None)
                    snapshot = self.storage._remove(conn, form.stream_id, episode.episode_id, form.operation_month, validated.values, snapshot.revision)
                return MeterCommitResult(snapshot, self.storage._activation_facts(conn, form.stream_id))
        except MeteringConflictError as error:
            raise ConflictError(str(error)) from error
        except (MeteringStorageError, MeteringError) as error:
            raise ValidationError(str(error)) from error
