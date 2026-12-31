"""Exact public-population accounting plus independent observable-output falsifiers."""
import ast
import sys
import unittest
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from application.desktop.contract import ConflictError
from composition import build_desktop_workflow
from tests.test_household_periods import HouseholdFixture

ROOT = Path(__file__).resolve().parents[1]


RUNTIME_DIRECTORIES = ('core', 'adapters', 'application', 'composition', 'presentation', 'gtk_ui', 'qt_ui')
DISPOSITIONS = {'integrated', 'retained-legacy', 'generic-non-target'}


def runtime_paths(root=ROOT):
    return sorted({path.relative_to(root).as_posix() for directory in RUNTIME_DIRECTORIES for path in (root / directory).rglob('*.py')} | {path.relative_to(root).as_posix() for path in root.glob('*.py')})


def syntax_text(node):
    """The same text on every supported Python; since 3.13 empty lists are left out by default."""
    if sys.version_info >= (3, 13):
        return ast.dump(node, show_empty=True)
    return ast.dump(node)


def residual_candidates(path, source):
    """Five settled syntactic classes; IDs survive line-only formatting changes."""
    import hashlib
    import re
    from collections import Counter

    result, counts = [], Counter()
    presets = {'gas', 'gas_dist', 'water', 'electricity', 'garbage'}
    sql = re.compile(r'\b(?:FROM|JOIN|INTO|UPDATE|TABLE|REFERENCES)\s+(?:IF\s+NOT\s+EXISTS\s+)?["`\[]?(?:periods|charges|service_accounts|payments|account_ledger)\b', re.I)

    def has_identifier(node, names):
        return any((isinstance(n, ast.Name) and n.id in names) or (isinstance(n, ast.Attribute) and n.attr in names) for n in ast.walk(node))

    def has_key(node):
        return has_identifier(node, {'service_key', 'preset_key'}) or any(isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in {'service_key', 'preset_key'} for n in ast.walk(node))

    def add(kind, node, owner):
        expression = syntax_text(node)
        key = (kind, path, owner, expression)
        counts[key] += 1
        identity = repr((*key, counts[key])).encode()
        result.append((kind + ':' + hashlib.sha256(identity).hexdigest()[:20], kind, path, owner, node.lineno, ast.unparse(node)))

    def walk(node, owner='<module>', depth=0):
        is_function = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        current = owner + '.' + node.name if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) else owner
        if isinstance(node, ast.Subscript) and has_key(node.slice):
            add('preset-instance', node, owner)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {'get', '__getitem__'} and node.args and has_key(node.args[0]):
            add('preset-instance', node, owner)
        elif isinstance(node, ast.Compare) and any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops) and has_identifier(node, {'service_key', 'preset_key'}) and any(isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in presets for n in ast.walk(node)):
            add('preset-instance', node, owner)
        if isinstance(node, (ast.Constant, ast.JoinedStr)):
            value = node.value if isinstance(node, ast.Constant) else ast.unparse(node)
            if isinstance(value, str) and sql.search(value):
                add('global-sql', node, owner)
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ''
            if name in {'list_periods', 'load_period', 'details', 'quick_report', 'period_form', 'export_form'}:
                add('month-read', node, owner)
            if name == 'getattr' and len(node.args) >= 3 and isinstance(node.args[1], ast.Constant) and node.args[1].value in {'household_id', 'household'}:
                add('household-fallback', node, owner)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and has_identifier(node, {'household_id', 'household'}):
            add('household-fallback', node, owner)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == 0 and has_identifier(node.value, {'households', 'list_households'}):
            add('household-fallback', node, owner)
        if isinstance(node, ast.Lambda) or (is_function and (depth > 0 or node.name.startswith(('on_', '_on_')))):
            body = node.body if isinstance(node, ast.Lambda) else ast.Module(body=node.body, type_ignores=[])
            if any(isinstance(n, ast.Attribute) and n.attr in {'context', 'selection', 'household_id'} for n in ast.walk(body)) or any(isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute)) and (n.func.id if isinstance(n.func, ast.Name) else n.func.attr) in {'get_context', 'get_selection', 'current_context'} for n in ast.walk(body)):
                add('current-selection-callback', node, owner)
        for child in ast.iter_child_nodes(node):
            walk(child, current, depth + int(is_function))
    walk(ast.parse(source))
    return result


def accounting_rows(spec, marker):
    table = spec.split('<!-- ' + marker + ' START -->')[1].split('<!-- ' + marker + ' END -->')[0]
    return [tuple(part.strip().strip('`') for part in line.split('|')[1:-1]) for line in table.splitlines() if line.startswith('| `')]


def validate_accounting(actual, rows):
    keys = [row[0] for row in rows]
    if len(keys) != len(set(keys)) or set(keys) != set(actual):
        raise AssertionError('Missing, duplicate or stale accounting: ' + repr(set(actual).symmetric_difference(keys)))
    for row in rows:
        if len(row) != 4 or row[1] not in DISPOSITIONS or not row[2] or not row[3]:
            raise AssertionError('Invalid disposition/reason/locator: ' + repr(row))
        if row[1] == 'integrated' and 'test' not in row[3]:
            raise AssertionError('Integrated residual requires behavioral test: ' + repr(row))


class PrimaryAccountingTests(unittest.TestCase):
    def test_runtime_files_have_exact_dispositions_for_each_native_population(self):
        spec = (ROOT / 'docs/household-integration-spec.md').read_text()
        rows = accounting_rows(spec, 'RUNTIME ACCOUNTING')
        paths = runtime_paths()
        validate_accounting(paths, rows)
        def gtk_path(path):
            return path.startswith(('gtk_ui/', 'composition/gtk_')) or path == 'app_gtk.py'

        def qt_path(path):
            return path.startswith('qt_ui/') or path == 'app_qt.py'

        populations = (gtk_path, qt_path, lambda path: not (gtk_path(path) or qt_path(path)))
        for population in populations:
            with self.subTest(population=population):
                self.assertEqual({p for p in paths if population(p)}, {r[0] for r in rows if population(r[0])})

    def test_runtime_discovery_includes_root_and_all_runtime_directories(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            root = Path(directory)
            expected = {'db_future_schema.py'}
            for path in ['db_future_schema.py', *(name + '/nested/owner.py' for name in RUNTIME_DIRECTORIES),
                         'tests/ignored.py', 'qt_delivery/ignored.py', '.tmp.codex/ignored.py', 'docs/ignored.py']:
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('')
                if path.split('/')[0] in RUNTIME_DIRECTORIES:
                    expected.add(path)
            self.assertEqual(expected, set(runtime_paths(root)))

    def test_first_party_root_import_destinations_are_documented(self):
        rows = accounting_rows((ROOT / 'docs/household-integration-spec.md').read_text(), 'RUNTIME ACCOUNTING')
        documented = {row[0] for row in rows}
        root_modules = {p.stem: p.name for p in ROOT.glob('*.py')}
        edges = set()
        for path in runtime_paths():
            for node in ast.walk(ast.parse((ROOT / path).read_text())):
                modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                           else [node.module] if isinstance(node, ast.ImportFrom) and not node.level else [])
                for module in modules:
                    if module and module.split('.')[0] in root_modules:
                        target = root_modules[module.split('.')[0]]
                        edges.add((path, target))
                        self.assertIn(target, documented)
        self.assertIn(('db_households.py', 'db_utility_configuration.py'), edges)

    def test_every_scanned_residual_has_one_explicit_disposition(self):
        spec = (ROOT / 'docs/household-integration-spec.md').read_text()
        candidates = [row for path in runtime_paths() for row in residual_candidates(path, (ROOT / path).read_text())]
        ids = [row[0] for row in candidates]
        self.assertEqual(len(ids), len(set(ids)))
        validate_accounting(ids, accounting_rows(spec, 'RESIDUAL ACCOUNTING'))

    def test_new_removed_duplicate_and_stale_inventory_rows_fail_closed(self):
        rows = [('core/example.py', 'generic-non-target', 'Formatting only', 'core/example.py:1')]
        validate_accounting({'core/example.py'}, rows)
        for actual, documented in (({'core/example.py', 'gtk_ui/new.py'}, rows), (set(), rows), ({'core/example.py'}, rows * 2), ({'core/example.py'}, [('stale.py', *rows[0][1:])])):
            with self.subTest(actual=actual, documented=documented), self.assertRaises(AssertionError):
                validate_accounting(actual, documented)
        for row in (('x', 'unknown', 'reason', 'x:1'), ('x', 'integrated', 'reason', 'x:1'), ('x', 'generic-non-target', '', 'x:1'), ('x', 'generic-non-target', 'reason', '')):
            with self.subTest(row=row), self.assertRaises(AssertionError):
                validate_accounting({'x'}, [row])

    def test_scanner_new_shapes_need_explicit_dispositions(self):
        snippets = {
            'preset-instance': "registry[service_key]; registry.get(item.preset_key); row['service_key']; service_key == 'garbage'",
            'global-sql': "sql = 'SELECT * FROM charges'; sql = f'SELECT * FROM payments WHERE id={key}'; sql = 'CREATE TABLE IF NOT EXISTS periods (id)'",
            'month-read': 'reader.list_periods(); load_period(month); workflow.export_form()',
            'household-fallback': "household_id or 'fallback'; getattr(row, 'household_id', None); households[0]",
            'current-selection-callback': 'callback = lambda: workflow.context\ndef outer():\n    def clicked():\n        return workflow.selection.household_id\n',
        }
        for kind, source in snippets.items():
            with self.subTest(kind=kind):
                candidates = residual_candidates('synthetic.py', source)
                self.assertTrue(any(row[1] == kind for row in candidates))
                with self.assertRaises(AssertionError):
                    validate_accounting([row[0] for row in candidates], [])
                self.assertEqual([r[0] for r in candidates], [r[0] for r in residual_candidates('synthetic.py', '\n' + source)])
        duplicate = residual_candidates('synthetic.py', 'reader.list_periods(); reader.list_periods()')
        self.assertEqual(2, len(duplicate))
        self.assertNotEqual(duplicate[0][0], duplicate[1][0])
        self.assertEqual([], residual_candidates('synthetic.py', 'callback = lambda retained=context: dispatch(retained)'))

    def test_every_native_citation_resolves_in_its_own_toolkit(self):
        spec = (ROOT / 'docs/household-integration-spec.md').read_text()
        table = spec.split('<!-- DESTINATION EVIDENCE START -->')[1].split('<!-- DESTINATION EVIDENCE END -->')[0]
        for toolkit, native in (('GTK', 'gtk'), ('Qt', 'qt')):
            primary = ROOT / 'tests' / f'{native}_household_conformance.py'
            groups = sorted(primary.parent.glob(f'{native}_household_*_conformance.py'))
            shared = [primary.parent / 'parity' / name for name in (
                'catalogue_cases.py', 'household_cases.py', 'household_screen_cases.py',
            )]
            trees = [ast.parse(path.read_text()) for path in (primary, *groups, *shared)]
            methods = {node.name for tree in trees for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
            rows = {line.split('|')[2].strip(): line for line in table.splitlines() if line.startswith('| ' + toolkit + ' |')}
            for line in rows.values():
                for method in line.split('|')[3].strip().split('; '):
                    self.assertIn(method, methods, (toolkit, method))
            self.assertIn('test_native_period_validation_recovery', rows['Period'])
            for destination in ('Accounts', 'Dashboard'):
                self.assertIn('test_native_financial_validation_recovery', rows[destination])
            for destination in ('Details', 'Quick report', 'Clipboard'):
                self.assertIn('test_native_saved_role_report_clipboard', rows[destination])
            local_methods = {node.name for node in trees[0].body if isinstance(node, ast.ClassDef) for node in node.body if isinstance(node, ast.FunctionDef)}
            self.assertTrue({'test_native_financial_validation_recovery', 'test_native_saved_role_report_clipboard'} <= local_methods)
            for destination in ('Dashboard', 'History', 'Details', 'Quick report', 'Clipboard', 'Excel'):
                self.assertIn('test_native_retained_navigation_and_clipboard', rows[destination])

    def test_every_protocol_and_facade_method_has_one_tracked_disposition(self):
        methods = set()
        for path in ('application/desktop/interfaces.py', 'application/desktop/workflow.py'):
            tree = ast.parse((ROOT / path).read_text())
            for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
                methods.update(n.name for n in cls.body if isinstance(n, ast.FunctionDef) and not n.name.startswith('_') and n.name != 'context')
        spec = (ROOT / 'docs/household-integration-spec.md').read_text()
        table = spec.split('<!-- METHOD ACCOUNTING START -->')[1].split('<!-- METHOD ACCOUNTING END -->')[0]
        rows = [line.split('|')[1].strip(' `') for line in table.splitlines() if line.startswith('| `')]
        self.assertEqual(len(rows), len(set(rows)))
        self.assertEqual(methods, set(rows))

    def test_every_native_destination_has_both_toolkit_output_evidence(self):
        spec = (ROOT / 'docs/household-integration-spec.md').read_text()
        table = spec.split('<!-- DESTINATION EVIDENCE START -->')[1].split('<!-- DESTINATION EVIDENCE END -->')[0]
        rows = [tuple(part.strip() for part in line.split('|')[1:3]) for line in table.splitlines() if line.startswith('| GTK |') or line.startswith('| Qt |')]
        destinations = {'Onboarding', 'Workspace', 'Services', 'Accounts', 'Tariffs', 'Metering', 'Period', 'Dashboard', 'Reminders', 'History', 'Details', 'Quick report', 'Clipboard', 'Excel'}
        self.assertEqual({(toolkit, destination) for toolkit in ('GTK', 'Qt') for destination in destinations}, set(rows))
        self.assertEqual(28, len(rows))

    def test_r1_native_evidence_covers_every_repair_for_both_toolkits(self):
        spec = (ROOT / 'docs/household-integration-spec.md').read_text()
        table = spec.split('<!-- DESTINATION EVIDENCE START -->')[1].split('<!-- DESTINATION EVIDENCE END -->')[0]
        for toolkit, native in (('GTK', 'gtk'), ('Qt', 'qt')):
            rows = {parts[2].strip(): line for line in table.splitlines() if line.startswith('| ' + toolkit + ' |') for parts in [line.split('|')]}
            required = {
                'Tariffs': ('test_tariff_list_exposes_all_dated_rates_without_opening_editor',),
                'Period': ('test_empty_month_shell_save_and_stale_dialog',),
                'Metering': ('test_old_persisted_selection_keeps_shell_neutral_until_choice' if native == 'gtk' else 'test_neutral_startup_shell_creation_explicit_selection_and_routes',),
            }
            local = ast.parse((ROOT / ('tests/' + native + '_household_conformance.py')).read_text())
            shared = ast.parse((ROOT / 'tests/parity/household_cases.py').read_text())
            methods = {node.name for tree in (local, shared) for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
            for destination, names in required.items():
                for name in names:
                    self.assertIn(name, rows[destination])
                    self.assertIn(name, methods)


class DestinationFalsifierTests(HouseholdFixture):
    def setUp(self):
        super().setUp()
        self.install(self.a, 'a')
        self.install(self.b, 'b')
        self.hot = self.add_service(self.a, 'a', 'Hot water')
        self.save(self.a, '2026-01', '110')
        self.save(self.b, '2026-01', '107')
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 2, 21))
        self.workflow.select_household(self.a)

    def test_literal_bound_role_report_details_and_workbook_after_restart(self):
        household, service, account, plan = self.saved_role_fixture()
        saved = self.periods.read(household, '2026-01')
        self.change_saved_role_configuration(household, service, account, plan)
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 2, 21))
        workflow.select_household(household)
        details = workflow.details('2026-01')
        rows = details.utilities[0].readings
        assert rows is not None
        self.assertEqual([('Ніч', '100 кВт·год', '90 кВт·год', '10 кВт·год'), ('День', '250 кВт·год', '230 кВт·год', '20 кВт·год')], [tuple(row.values) for row in rows.rows])
        item = workflow.quick_report('2026-01').cards[0].items[0]
        self.assertEqual('Реквізити + показники (Ніч/День):', item.label)
        self.assertEqual('RPT-1 100 250', item.text)
        workbook = workflow.build_export(workflow.export_form().submission('2026-01', '2026-01')).workbook
        buffer = BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        reopened = load_workbook(buffer, data_only=True)
        self.assertEqual([('night', 'Ніч', 100, 90), ('day', 'День', 250, 230)], list(reopened['Показники'].iter_rows(min_row=5, min_col=4, max_col=7, values_only=True)))
        self.assertEqual(50, reopened['Періоди']['B5'].value)
        self.assertEqual(saved, self.periods.read(household, '2026-01'))

    def test_restart_all_read_destinations_and_saved_workbook_literal_cells(self):
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 2, 21))
        assert workflow.context is not None
        self.assertEqual(self.a, workflow.context.household_id)
        dashboard = workflow.dashboard()
        self.assertEqual({'Water', 'Hot water'}, {c.title for c in dashboard.cards})
        self.assertEqual({'123.00 грн'}, {a.display for c in dashboard.cards for a in c.amounts if a.key == 'calculated'})
        self.assertEqual(2, len(dashboard.reminders))
        self.assertEqual('Усі показники подано. Нарахування виконано.', dashboard.reminders[0].message)
        self.assertFalse(any('потрібні показники за' in r.message for r in dashboard.reminders))
        self.assertEqual('У вас є неоплачені комунальні послуги за попередні періоди.', dashboard.reminders[1].message)
        self.assertEqual('0.00 грн', workflow.history().periods[0].paid_total_display)
        self.assertEqual('246.00 грн', workflow.details('2026-01').summary.rows[-1].values[3])
        report = workflow.quick_report('2026-01')
        self.assertEqual({'Water', 'Hot water'}, {c.title for c in report.cards})
        self.assertEqual(['110', '110'], [item.text for card in report.cards for item in card.items])
        artifact = workflow.build_export(workflow.export_form().submission('2026-01', '2026-01'))
        data = BytesIO()
        artifact.workbook.save(data)
        data.seek(0)
        workbook = load_workbook(data, data_only=True)
        self.assertEqual(self.a, workbook['Про експорт']['B4'].value)
        self.assertEqual(246, workbook['Періоди']['B5'].value)
        self.assertEqual(246, workbook['Розрахунки']['E5'].value)
        self.assertEqual(110, workbook['Показники']['F5'].value)
        self.assertEqual('Комуналка_A_2026-01.xlsx', artifact.suggested_filename)
        workflow.select_household(self.b)
        self.assertEqual('87.00 грн', workflow.details('2026-01').summary.rows[-1].values[3])
        self.assertEqual(['107'], [item.text for card in workflow.quick_report('2026-01').cards for item in card.items])

    def test_old_account_remains_payable_and_foreign_stale_commands_leave_literal_balances(self):
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 3, 21))
        workflow.select_household(self.a)
        old = self.accounts[self.a].account_id
        replacement = workflow.create_account(workflow.context, 'Replacement')
        assignment = workflow.assignment_form(self.services[self.a].service_id, '2026-03')
        from dataclasses import replace
        workflow.submit_assignment(replace(assignment, account_id=replacement.account_id))
        self.assertEqual(Decimal('-246'), workflow.account_settlement(old).balance)
        self.assertEqual(Decimal('0'), workflow.account_settlement(replacement.account_id).balance)
        retained = workflow.balance_adjustment_form(old).submission('credit', '5', 'Synthetic')
        workflow.select_household(self.b)
        with self.assertRaises(ConflictError):
            workflow.submit_balance_adjustment(retained)
        with self.assertRaises((ValueError, ConflictError)):
            workflow.account_settlement(old)
        self.assertEqual(Decimal('-87'), workflow.account_settlement(self.accounts[self.b].account_id).balance)
        workflow.select_household(self.a)
        self.assertEqual(Decimal('-246'), workflow.account_settlement(old).balance)
