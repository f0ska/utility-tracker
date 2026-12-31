"""Shared rate proposals and atomic previous-month saved-input corrections."""
import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from secrets import token_urlsafe

from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.plans import read_plan
from adapters.sqlite_households.saved_state import charge_write_scope
from application.desktop.household_contract import SharedPlanPreview, SharedRateEdit
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.households import HouseholdConflictError, HouseholdContext, HouseholdError
from core.period_workflow import (
    NamedValue,
    UtilityPeriodInput,
    calculate_utility_period,
)
from core.services import BillingMode


class HouseholdTariffs:
    def __init__(self, households: SQLiteHouseholds, clock=date.today):
        self.households = households
        self.clock = clock
        self._pending = {}

    def _month(self):
        return self.clock().strftime('%Y-%m')

    @staticmethod
    def _proposed(plan, edits):
        keys = {c.key for c in plan.components}
        if not edits or len({(e.component_key, e.effective_from) for e in edits}) != len(edits):
            raise HouseholdError('Exact nonempty rate edits required')
        for edit in edits:
            try:
                valid_date = date.fromisoformat(edit.effective_from).isoformat() == edit.effective_from
            except (TypeError, ValueError):
                valid_date = False
            if edit.component_key not in keys or not valid_date:
                raise HouseholdError('Invalid rate component/date')
            if edit.value is not None and (not isinstance(edit.value, Decimal) or not edit.value.is_finite() or edit.value < 0):
                raise HouseholdError('Invalid tariff value')
        components = []
        for component in plan.components:
            rates = {r.effective_from: r.value for r in component.rates}
            rates.update({e.effective_from: e.value for e in edits if e.component_key == component.key})
            components.append(replace(component, rates=tuple(TariffRateDefinition(d, v) for d, v in sorted(rates.items()))))
        return replace(plan, components=tuple(components))

    @staticmethod
    def _population(conn, plan_id):
        # All historical/future assignments and saved charges are token authority,
        # not merely currently selected household or currently active consumers.
        queries = (
            ('assignments', '''
                SELECT a.*, s.revision AS service_revision, s.title, h.name,
                       EXISTS(SELECT 1 FROM household_archive_status ar WHERE ar.household_id=a.household_id) AS archived
                FROM household_assignments a
                JOIN household_services s USING(household_id,service_id)
                JOIN metering_households h USING(household_id)
                WHERE a.plan_id=? ORDER BY a.household_id,a.service_id,a.effective_month
            '''),
            ('charges', '''
                SELECT c.*, EXISTS(SELECT 1 FROM household_archive_status ar WHERE ar.household_id=c.household_id) AS archived
                FROM household_charges c WHERE plan_id=? ORDER BY household_id,month,service_id
            '''),
            ('provenance', 'SELECT p.* FROM household_charge_provenance p JOIN household_charges c USING(household_id,month,service_id) WHERE c.plan_id=? ORDER BY p.household_id,p.month,p.service_id'),
            ('inputs', 'SELECT i.* FROM household_charge_inputs i JOIN household_charges c USING(household_id,month,service_id) WHERE c.plan_id=? ORDER BY i.household_id,i.month,i.service_id,i.component_key'),
            ('lines', 'SELECT l.* FROM household_charge_lines l JOIN household_charges c USING(household_id,month,service_id) WHERE c.plan_id=? ORDER BY l.household_id,l.month,l.service_id,l.line_index'),
        )
        return tuple((kind, tuple(tuple(row) for row in conn.execute(query, (plan_id,)))) for kind, query in queries)

    @staticmethod
    def _calculation(conn, row, proposed):
        identity = (row['household_id'], row['month'], row['service_id'])
        payload = json.loads(conn.execute('SELECT payload FROM household_charge_provenance WHERE household_id=? AND month=? AND service_id=?', identity).fetchone()[0])
        if 'source_kind' in payload:
            from adapters.household_migration_history import imported_calculation
            return imported_calculation(row, proposed, json.dumps(payload))
        frozen = payload['plan']
        rates = {c.key: c.rates for c in proposed.components}
        components = tuple(TariffComponentDefinition(c['key'], c['title'], ChargeKind(c['kind']), c['unit'], c['channel_key'], rates[c['key']]) for c in frozen['components'])
        definition = UtilityDefinition(row['service_id'], row['title'], BillingMode.METERED, components=components)
        quantities = tuple(NamedValue(r[0], Decimal(r[1])) for r in conn.execute('SELECT component_key,value FROM household_charge_inputs WHERE household_id=? AND month=? AND service_id=? ORDER BY component_key', identity))
        metered = tuple(NamedValue(q['key'], Decimal(q['value'])) for q in payload['metered_quantities'])
        bounds = payload.get('agreement_interval')
        interval = (date.fromisoformat(bounds[0]), date.fromisoformat(bounds[1])) if bounds else None
        calculation = calculate_utility_period(
            row['month'], definition, UtilityPeriodInput(row['service_id'], quantities=quantities),
            metered_quantities=metered, agreement_interval=interval,
        )
        if calculation is None:
            raise HouseholdError('Saved calculated charge has no calculation')
        return calculation, payload

    def _eligible(self, conn, proposed, month):
        previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).strftime('%Y-%m')
        result = []
        candidates = conn.execute('''
            SELECT * FROM household_charges c
            WHERE plan_id=? AND month=? AND calculated IS NOT NULL
              AND billing_method NOT IN ('monthly_amount','legacy_quantity')
              AND NOT EXISTS (SELECT 1 FROM household_archive_status a WHERE a.household_id=c.household_id)
            ORDER BY household_id,service_id
        ''', (proposed.plan_id, previous))
        openings = {}
        for row in candidates:
            household = row['household_id']
            if household not in openings:
                openings[household] = self.households.reporting_month_in(conn, household).month
            if openings[household] != previous:
                continue
            calculation, _ = self._calculation(conn, row, proposed)
            old = tuple((r['component_key'], None if r['quantity'] is None else Decimal(r['quantity']), Decimal(r['rate']), Decimal(r['amount']), r['interval_start'], r['interval_end']) for r in conn.execute('SELECT * FROM household_charge_lines WHERE household_id=? AND month=? AND service_id=? ORDER BY line_index', (row['household_id'], row['month'], row['service_id'])))
            new = tuple((line.name, line.consumption, line.rate, line.amount, line.interval_start, line.interval_end) for line in calculation.lines)
            if old != new:
                result.append((row['household_id'], row['month'], row['service_id']))
        return tuple(result)

    def preview(self, context: HouseholdContext, plan_id: str, expected_revision: int, edits: tuple[SharedRateEdit, ...]):
        with self.households.transaction(write=True) as conn:
            if context.household_id is not None and not conn.execute('SELECT 1 FROM metering_households WHERE household_id=?', (context.household_id,)).fetchone():
                raise HouseholdError('Unknown household')
            plan = read_plan(conn, plan_id)
            if plan.revision != expected_revision:
                raise HouseholdConflictError('Plan revision changed')
            proposed = self._proposed(plan, edits)
            month = self._month()
            population = self._population(conn, plan_id)
            attached = tuple(tuple(r) for r in conn.execute('SELECT DISTINCT a.household_id,a.service_id,h.name,s.title FROM household_assignments a JOIN household_services s USING(household_id,service_id) JOIN metering_households h USING(household_id) WHERE a.plan_id=? ORDER BY a.household_id,a.service_id', (plan_id,)))
            preview = SharedPlanPreview(context, token_urlsafe(32), plan_id, month, attached, self._eligible(conn, proposed, month))
            self._pending[preview.token] = (preview, plan, proposed, edits, population)
            return preview

    def cancel(self, token):
        self._pending.pop(token, None)

    def confirm(self, context, token, correct_all=False):
        pending = self._pending.pop(token, None)
        if pending is None:
            raise HouseholdConflictError('Confirmation is unavailable or already used')
        preview, plan, proposed, edits, population = pending
        if context != preview.context or self._month() != preview.trusted_month or type(correct_all) is not bool:
            raise HouseholdConflictError('Selection or trusted month changed')
        with self.households.transaction(write=True) as conn:
            if self._month() != preview.trusted_month or read_plan(conn, plan.plan_id) != plan or self._population(conn, plan.plan_id) != population or self._eligible(conn, proposed, preview.trusted_month) != preview.eligible:
                raise HouseholdConflictError('Shared plan or affected population changed')
            for edit in edits:
                conn.execute('INSERT INTO household_plan_rates VALUES (?,?,?,?) ON CONFLICT(plan_id,component_key,effective_from) DO UPDATE SET value=excluded.value', (plan.plan_id, edit.component_key, edit.effective_from, None if edit.value is None else str(edit.value)))
            conn.execute('UPDATE household_plans SET revision=revision+1 WHERE plan_id=?', (plan.plan_id,))
            if correct_all and preview.eligible:
                with charge_write_scope(conn, 'correction', preview.eligible):
                    for identity in preview.eligible:
                        row = conn.execute('SELECT * FROM household_charges WHERE household_id=? AND month=? AND service_id=?', identity).fetchone()
                        calculation, payload = self._calculation(conn, row, proposed)
                        original = {k: v for k, v in payload.items() if k != 'corrections'}
                        payload['corrections'].append({'plan_revision': plan.revision + 1, 'trusted_month': preview.trusted_month})
                        if original != {k: v for k, v in payload.items() if k != 'corrections'}:
                            raise HouseholdError('Correction changed measurement provenance')
                        conn.execute('UPDATE household_charges SET calculated=?,revision=revision+1 WHERE household_id=? AND month=? AND service_id=?', (str(calculation.total), *identity))
                        conn.execute('DELETE FROM household_charge_lines WHERE household_id=? AND month=? AND service_id=?', identity)
                        components = {c.key: c for c in proposed.components}
                        for index, line in enumerate(calculation.lines):
                            component = components[line.name]
                            conn.execute('INSERT INTO household_charge_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (*identity, index, component.key, component.title, component.kind.value, component.unit, None if line.consumption is None else str(line.consumption), str(line.rate), str(line.amount), line.interval_start, line.interval_end))
                        conn.execute('UPDATE household_charge_provenance SET payload=? WHERE household_id=? AND month=? AND service_id=?', (json.dumps(payload, sort_keys=True, separators=(',', ':')), *identity))
            if self._month() != preview.trusted_month:
                raise HouseholdConflictError('Trusted month changed during correction')
            if correct_all and any(
                self.households.reporting_month_in(conn, household).month != month
                for household, month in sorted({(household, month) for household, month, _ in preview.eligible})
            ):
                raise HouseholdConflictError('Reporting month closed during correction')
        return self.households.get_plan(plan.plan_id)
