"""Repository-wide accounting and independent runtime boundary falsifiers."""
import ast
import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORDS = {
    'Household', 'HouseholdManagementRow', 'Supplier', 'SupplierAccount', 'StreamSnapshot',
}
ERRORS = {'MeteringStorageError', 'MeteringConflictError', 'MeteringUnknownIdentityError'}
RETIRED_MODULES = {
    'adapters.normalized_tariff_workflow', 'adapters.normalized_workflow', 'adapters.period_editor',
    'adapters.sqlite_accounts', 'adapters.sqlite_catalog', 'adapters.sqlite_defaults', 'adapters.tariff_settings',
    'application.metering_storage', 'core.accounts', 'core.defaults', 'core.period_editor',
    'core.tariff_settings', 'core.tariff_workflow', 'ui.accounts', 'ui.tariffs',
    'gtk_ui.accounts', 'gtk_ui.tariffs',
    'qt_ui.accounts', 'qt_ui.metering', 'qt_ui.tariffs',
}
RETIRED_SYMBOLS = {
    'select_legacy', 'allow_legacy', 'import_legacy_reading', 'SQLiteInitialConfiguration',
    'CompleteInitialConfiguration', 'OnboardingWorkflow', 'OnboardingState',
    'SQLiteNormalizedPeriodWorkflow', 'SQLiteNormalizedTariffWorkflow', 'SQLitePeriodEditor',
    'SQLiteUtilityCatalog', 'SQLiteAccounts', 'SQLiteAccountLedger', 'SQLiteQuantityDefaults', 'SQLiteTariffSettingsReader',
    'list_activations', 'list_catalog_choices', 'get_service_binding', 'save_service_binding',
    'load_preparation_facts', 'commit_preparation', 'calculate_service_period', 'MeteringStorage',
    'MeteringComponentChoice', 'MeteringServiceChoice', 'PreparationMapping', 'PreparationFacts',
    'PreparedMeterOperation', 'MeterOperationResult', 'ComponentBinding', 'ServiceBinding',
    'MeteredServiceCalculation', 'IncompleteMeterQuantitiesError', 'authorized_write',
    'open_balance_adjustment', 'on_adjust_balance_clicked', 'on_cancel_balance_adjustment_clicked',
    'GtkBalanceAdjustmentForm', 'GtkBalanceAdjustmentCancellationForm',
    'QtBalanceAdjustmentForm', 'QtBalanceAdjustmentCancellationForm',
}
SOURCE_SURFACES = {
    'adapters.normalized_periods': {'NormalizedPeriodReader': {'get_utility_details', '_details', '_project'}},
}
LAZY_COMPOSITION_EXPORTS = {'DesktopApplication', 'build_desktop_application', 'build_desktop_workflow'}


def sources():
    result = {}
    for directory, children, files in os.walk(ROOT):
        children[:] = [child for child in children if not child.startswith('.') and child != '__pycache__']
        for filename in files:
            if filename.endswith('.py'):
                path = Path(directory) / filename
                relative = path.relative_to(ROOT).with_suffix('')
                parts = list(relative.parts)
                if parts[-1] == '__init__':
                    parts.pop()
                result['.'.join(parts)] = (path, ast.parse(path.read_text()))
    return result


def imports(module, path, tree):
    """Include nested, aliased, relative and star imports."""
    package = module if path.name == '__init__.py' else module.rpartition('.')[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name, alias
        elif isinstance(node, ast.ImportFrom):
            target = node.module or ''
            if node.level:
                target = importlib.util.resolve_name('.' * node.level + target, package)
            for alias in node.names:
                yield node, target, alias


class ArchitectureBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = sources()

    def test_neutral_imports_with_persistence_unavailable(self):
        script = '''
import importlib.abc
import sys
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'adapters', 'db', 'db_metering'}:
            raise AssertionError('persistence import: ' + fullname)
sys.meta_path.insert(0, Guard())
import core.metering_records
import application.desktop.metering_contract
import application.desktop.metering_workflow
import application.desktop.household_workflow
import application.household_storage
import application.desktop.workflow
assert 'application.composition' not in sys.modules
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_neutral_source_import_ownership(self):
        neutral = ('application.desktop.metering_contract', 'application.desktop.metering_workflow', 'application.household_storage', 'application.desktop.household_contract', 'application.desktop.household_workflow', 'application.desktop.workflow', 'application.desktop.billing_workflow', 'application.desktop.settings_workflow', 'application.desktop.period_workflow', 'application.desktop.read_workflow')
        for module in neutral:
            path, tree = self.sources[module]
            for node, target, _ in imports(module, path, tree):
                self.assertNotIn(target.split('.')[0], {'adapters', 'db', 'db_metering'}, (module, node.lineno, target))
        path, tree = self.sources['core.metering_records']
        for _, target, _ in imports('core.metering_records', path, tree):
            self.assertNotIn(target.split('.')[0], {'adapters', 'application', 'db', 'db_metering', 'ui', 'gtk_ui', 'qt_ui'})
        path, tree = self.sources['adapters.sqlite_catalog_reader']
        for _, target, _ in imports('adapters.sqlite_catalog_reader', path, tree):
            self.assertTrue(target.startswith('core.') or target in sys.stdlib_module_names, target)

    def test_workspace_exclusive_declarations_and_exports_are_removed(self):
        production = {name: source for name, source in self.sources.items() if name.split('.')[0] != 'tests'}
        self.assertTrue(RETIRED_MODULES.isdisjoint(production), RETIRED_MODULES & production.keys())
        for module, (path, tree) in production.items():
            for node in ast.walk(tree):
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.assertNotIn(node.name, RETIRED_SYMBOLS, (path, node.lineno))
                if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, ast.Name):
                            self.assertNotIn(target.id, RETIRED_SYMBOLS, (path, node.lineno))
                    if any(isinstance(target, ast.Name) and target.id == '__all__' for target in targets):
                        for value in ast.walk(node):
                            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                                self.assertNotIn(value.value, RETIRED_SYMBOLS, (path, value.lineno))
            for node, target, alias in imports(module, path, tree):
                self.assertTrue({target, target + '.' + alias.name}.isdisjoint(RETIRED_MODULES), (path, node.lineno))
                self.assertTrue({alias.name, alias.asname}.isdisjoint(RETIRED_SYMBOLS), (path, node.lineno))
        _, ledger = production['adapters.sqlite_account_ledger']
        self.assertEqual(
            {'read_source_account_ledger'},
            {node.name for node in ledger.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))},
        )
        for module, classes in SOURCE_SURFACES.items():
            _, tree = production[module]
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name in classes:
                    public = {child.name for child in node.body
                              if isinstance(child, ast.FunctionDef) and child.name != '__init__'}
                    self.assertEqual(classes[node.name], public, module)

    def test_desktop_launch_import_graph_reaches_household_storage(self):
        production = {name: source for name, source in self.sources.items() if name.split('.')[0] != 'tests'}
        graph = {}
        for module, (path, tree) in production.items():
            edges = set()
            for _, target, alias in imports(module, path, tree):
                candidates = [target, target + '.' + alias.name]
                if target == 'application' and alias.name in LAZY_COMPOSITION_EXPORTS | {'*'}:
                    candidates.append('application.composition')
                for candidate in candidates:
                    while candidate:
                        if candidate in production and candidate != module:
                            edges.add(candidate)
                        candidate = candidate.rpartition('.')[0]
            graph[module] = edges

        for start in ('app_gtk', 'app_qt', 'application.composition'):
            pending = [start]
            seen = set()
            while pending:
                module = pending.pop()
                if module in seen:
                    continue
                seen.add(module)
                pending.extend(graph[module] - seen)
            self.assertTrue({
                'application.composition', 'db', 'adapters.sqlite_households',
                'adapters.household_periods', 'adapters.household_ledger', 'adapters.household_metering',
            }.issubset(seen), (start, seen))
            self.assertTrue(seen.isdisjoint(RETIRED_MODULES | {
                'legacy_recovery', 'household_migration', 'adapters.household_migration',
                'adapters.normalized_periods', 'adapters.sqlite_account_ledger',
            }), (start, seen))

    def test_complete_moved_symbol_accounting(self):
        # All repository Python files, including tests, are in this population.
        old_owners = {'adapters.sqlite_metering', 'db_metering'}
        moved = RECORDS | ERRORS | {'load_utility_definition'}
        for module, (path, tree) in self.sources.items():
            aliases = {}
            for node, target, alias in imports(module, path, tree):
                if isinstance(node, ast.Import):
                    aliases[alias.asname or alias.name.split('.')[0]] = alias.name if alias.asname else alias.name.split('.')[0]
                else:
                    aliases[alias.asname or alias.name] = target + '.' + alias.name
                    if target in old_owners:
                        self.assertNotIn(alias.name, moved | {'*'}, (module, node.lineno, target, alias.name))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name in RECORDS | ERRORS:
                    self.assertEqual(module, 'core.metering_records', (module, node.name))
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == 'load_utility_definition':
                    self.assertEqual(module, 'adapters.sqlite_catalog_reader')
                if isinstance(node, ast.Attribute):
                    parts = []
                    value = node
                    while isinstance(value, ast.Attribute):
                        parts.insert(0, value.attr)
                        value = value.value
                    if isinstance(value, ast.Name):
                        resolved = aliases.get(value.id, value.id) + '.' + '.'.join(parts)
                        owner, _, symbol = resolved.rpartition('.')
                        if owner in old_owners:
                            self.assertNotIn(symbol, moved, (module, node.lineno, resolved))
        _, tree = self.sources['core.metering_records']
        self.assertEqual({node.name for node in tree.body if isinstance(node, ast.ClassDef)}, RECORDS | ERRORS)

    def test_canonical_records_and_error_identity(self):
        import dataclasses

        import db_metering
        from core import metering_records
        for name in RECORDS:
            record = getattr(metering_records, name)
            self.assertTrue(dataclasses.is_dataclass(record))
            self.assertTrue(record.__dataclass_params__.frozen)
        self.assertIs(vars(db_metering)["MeteringStorageError"], metering_records.MeteringStorageError)
        self.assertEqual(metering_records.MeteringStorageError.__bases__, (ValueError,))
        self.assertEqual(metering_records.MeteringConflictError.__bases__, (ValueError,))
        self.assertEqual(metering_records.MeteringUnknownIdentityError.__bases__, (metering_records.MeteringStorageError,))
