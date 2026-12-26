"""Repository-wide accounting and independent runtime boundary falsifiers."""
import ast
import importlib.util
import os
import subprocess
import sys
import unittest
from collections import deque
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory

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
    'gtk_ui.accounts', 'gtk_ui.backup_settings', 'gtk_ui.drive_settings', 'gtk_ui.tariffs',
    'qt_ui.accounts', 'qt_ui.metering', 'qt_ui.onboarding', 'qt_ui.tariffs', 'qt_storage',
    'adapters.sqlite_households.legacy_configuration', 'core.utility_configuration',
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
    'HouseholdOnboardingWorkflow', 'SQLiteHouseholdInitialConfiguration', 'UtilityAgreementSetup', 'UtilityAgreementChange',
}
SOURCE_SURFACES = {
    'adapters.normalized_periods': {'NormalizedPeriodReader': {'get_utility_details', '_details', '_project'}},
}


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


STORAGE_PORTS = ('application.catalogue_storage', 'application.household_storage')
DESKTOP_NAMESPACE = {'application.desktop'}
GTK_HOST = 'composition.gtk_application'
LAUNCH = 'composition.launch'
GTK_ONLY = {'app_gtk', GTK_HOST, 'gtk_ui', 'gi'}
QT_ONLY = {'app_qt', 'qt_ui', 'PySide6'}
ENTRY_EXCLUSIONS = {
    'app_gtk': QT_ONLY,
    'app_qt': GTK_ONLY,
    'composition': GTK_ONLY | QT_ONLY,
    LAUNCH: GTK_ONLY | QT_ONLY,
    'composition.backup_session': GTK_ONLY | QT_ONLY,
    'composition.qt_application': GTK_ONLY,
}
DESKTOP_EXCLUSIONS = RETIRED_MODULES | {
    'legacy_recovery', 'household_migration', 'adapters.household_migration',
    'adapters.normalized_periods', 'adapters.sqlite_account_ledger', 'qt_delivery',
}


def literal_dynamic_imports(module, path, tree, statements):
    modules = {
        alias.asname or target: target
        for node, target, alias in statements
        if isinstance(node, ast.Import) and target in {'importlib', 'builtins'}
    }
    loaders = {'__import__'}
    loaders.update(
        alias.asname or alias.name for node, target, alias in statements
        if isinstance(node, ast.ImportFrom)
        and (target, alias.name) in {('importlib', 'import_module'), ('builtins', '__import__')}
    )
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        function = node.func
        if isinstance(function, ast.Name):
            is_loader = function.id in loaders
        elif isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name):
            is_loader = (modules.get(function.value.id), function.attr) in {
                ('importlib', 'import_module'), ('builtins', '__import__'),
            }
        else:
            is_loader = False
        name = node.args[0]
        if is_loader and isinstance(name, ast.Constant) and isinstance(name.value, str):
            target = name.value
            if target.startswith('.') and len(node.args) >= 2:
                package = node.args[1]
                if isinstance(package, ast.Constant) and isinstance(package.value, str):
                    target = importlib.util.resolve_name(target, package.value)
                elif isinstance(package, ast.Name) and package.id == '__package__':
                    parent = module if path.name == '__init__.py' else module.rpartition('.')[0]
                    target = importlib.util.resolve_name(target, parent)
            yield target


def explicit_graph(production):
    graph = {}
    for module, (path, tree) in production.items():
        statements = list(imports(module, path, tree))
        edges = set(literal_dynamic_imports(module, path, tree, statements))
        for node, target, alias in statements:
            submodule = f'{target}.{alias.name}'
            if isinstance(node, ast.ImportFrom) and submodule in production:
                edges.add(submodule)
            elif not (isinstance(node, ast.ImportFrom) and node.level and target == module):
                edges.add(target)
        graph[module] = edges
    return graph


def import_paths(graph: dict[str, set[str]], start: str, *, include_parents=True):
    """Find shortest import paths, including package initialization."""
    pending: deque[tuple[str, ...]] = deque([(start,)])
    seen = set()
    while pending:
        path = pending.popleft()
        module = path[-1]
        if module in seen:
            continue
        seen.add(module)
        yield path
        parent = module.rpartition('.')[0]
        if include_parents and parent:
            pending.append((*path, parent))
        pending.extend((*path, dependency) for dependency in sorted(graph.get(module, ())))


def forbidden_path(graph, start, forbidden, *, include_parents=True):
    for path in import_paths(graph, start, include_parents=include_parents):
        if any(path[-1] == name or path[-1].startswith(name + '.') for name in forbidden):
            return ' -> '.join(path)
    return None


def layer_violations(graph):
    shared = {'presentation', 'application', 'core', 'constants'}
    platform = {'paths', 'app_logging', 'export_delivery'}
    database = {name for name in graph if name.startswith('db_')} | {'db', 'database_safety'}
    allowed = {
        'core': {'core'},
        'application': {'application', 'core', 'constants'},
        'presentation': shared,
        'gtk_ui': shared | platform | {'gtk_ui', 'gi'},
        'qt_ui': shared | platform | {'qt_ui', 'qt_packaging', 'PySide6'},
        'adapters': {'adapters', 'application', 'core', 'constants', 'paths', 'sqlite3', 'openpyxl'} | database,
    }
    project_roots = {module.split('.')[0] for module in graph} | {'tests'}
    implementations = {'gi', 'PySide6', 'sqlite3', 'openpyxl'}
    for module in graph:
        layer = module.split('.')[0]
        if layer in allowed:
            violation = forbidden_path(graph, module, (project_roots | implementations) - allowed[layer])
            if violation:
                yield violation


def explicit_import_order(graph):
    # Parent initialization matters to reachability. Only source edges form cycles.
    return tuple(TopologicalSorter({
        module: edges & graph.keys() for module, edges in graph.items()
    }).static_order())


class ArchitectureBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = sources()
        cls.production = {
            name: source for name, source in cls.sources.items() if name.split('.')[0] != 'tests'
        }

    def test_neutral_imports_with_persistence_unavailable(self):
        script = '''
import importlib.abc
import sys
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'adapters', 'composition', 'db', 'db_metering'}:
            raise AssertionError('persistence import: ' + fullname)
sys.meta_path.insert(0, Guard())
import core.metering_records
import application.desktop.metering_contract
import application.desktop.metering_workflow
import application.desktop.household_workflow
import application.household_storage
import application.desktop.workflow
assert 'composition' not in sys.modules
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_storage_ports_import_without_desktop(self):
        script = '''
import importlib
import sys

class Guard:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'application.desktop' or fullname.startswith('application.desktop.'):
            raise AssertionError('desktop import: ' + fullname)

sys.meta_path.insert(0, Guard())
port = sys.argv[1]
assert 'application' not in sys.modules
assert importlib.import_module(port) is sys.modules[port]
'''
        for port in STORAGE_PORTS:
            with self.subTest(port=port):
                result = subprocess.run(
                    [sys.executable, '-B', '-c', script, port],
                    cwd=ROOT, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_neutral_source_import_ownership(self):
        neutral = ('application.desktop.metering_contract', 'application.desktop.metering_workflow', 'application.household_storage', 'application.desktop.household_contract', 'application.desktop.household_workflow', 'application.desktop.workflow', 'application.desktop.billing_workflow', 'application.desktop.settings_workflow', 'application.desktop.period_workflow', 'application.desktop.read_workflow')
        for module in neutral:
            path, tree = self.sources[module]
            for node, target, _ in imports(module, path, tree):
                self.assertNotIn(target.split('.')[0], {'adapters', 'composition', 'db', 'db_metering'}, (module, node.lineno, target))
        path, tree = self.sources['core.metering_records']
        for _, target, _ in imports('core.metering_records', path, tree):
            self.assertNotIn(target.split('.')[0], {'adapters', 'application', 'db', 'db_metering', 'ui', 'gtk_ui', 'qt_ui'})
        path, tree = self.sources['adapters.sqlite_catalog_reader']
        for _, target, _ in imports('adapters.sqlite_catalog_reader', path, tree):
            self.assertTrue(target.startswith('core.') or target in sys.stdlib_module_names, target)

    def test_workspace_exclusive_declarations_and_exports_are_removed(self):
        production = self.production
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

    def test_desktop_dispatches_service_edits_directly_to_storage(self):
        _, facade_tree = self.production['application.desktop.workflow']
        _, selection_tree = self.production['application.desktop.household_workflow']
        facade = next(node for node in facade_tree.body
                      if isinstance(node, ast.ClassDef) and node.name == 'DesktopWorkflow')
        selection = next(node for node in selection_tree.body
                         if isinstance(node, ast.ClassDef) and node.name == 'DesktopHouseholdWorkflow')
        for operation in ('prepare_service', 'commit_service'):
            with self.subTest(operation=operation):
                method = next(node for node in facade.body
                              if isinstance(node, ast.FunctionDef) and node.name == operation)
                dispatches = [ast.unparse(node.func) for node in ast.walk(method)
                              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                              and node.func.attr == operation]
                self.assertEqual([f'self.household.storage.{operation}'], dispatches)
                self.assertNotIn(operation, {node.name for node in selection.body
                                             if isinstance(node, ast.FunctionDef)})

    def test_explicit_production_imports_are_acyclic(self):
        graph = explicit_graph(self.production)
        self.assertEqual(set(graph), set(explicit_import_order(graph)))

    def test_layer_imports_include_standalone_dependencies(self):
        graph = explicit_graph(self.production)
        self.assertEqual(list(layer_violations(graph)), [])
        self.assertIsNone(forbidden_path(
            graph, 'core.service_catalogue', {'core.households'},
        ))

    def test_storage_ports_have_no_explicit_desktop_dependencies(self):
        graph = explicit_graph(self.production)
        for port in STORAGE_PORTS:
            with self.subTest(port=port):
                self.assertIn(port, graph)
                self.assertIsNone(forbidden_path(
                    graph, port, DESKTOP_NAMESPACE, include_parents=False,
                ))

    def test_desktop_launch_import_graph_reaches_household_storage(self):
        graph = explicit_graph(self.production)
        storage = {
            'composition', 'db', 'adapters.sqlite_households', 'adapters.household_periods',
            'adapters.household_ledger', 'adapters.household_metering',
        }
        for start, forbidden in ENTRY_EXCLUSIONS.items():
            with self.subTest(start=start):
                self.assertIn(start, graph)
                if start != 'composition.backup_session':
                    seen = {path[-1] for path in import_paths(graph, start)}
                    self.assertTrue(storage.issubset(seen), storage - seen)
                self.assertIsNone(forbidden_path(graph, start, forbidden | DESKTOP_EXCLUSIONS))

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


class ArchitectureEnforcementTests(unittest.TestCase):
    def test_import_linter_rejects_reversed_and_cross_toolkit_imports(self):
        with TemporaryDirectory() as directory:
            fixture = Path(directory)
            for package in ('core', 'application', 'composition', 'adapters', 'presentation', 'gtk_ui', 'qt_ui'):
                (fixture / package).mkdir()
                (fixture / package / '__init__.py').touch()
            (fixture / 'core' / 'model.py').write_text(
                'from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import application\n',
            )
            (fixture / 'qt_ui' / 'screen.py').write_text('import gtk_ui\n')
            result = subprocess.run(
                [sys.executable, '-c', 'from importlinter.cli import lint_imports_command; lint_imports_command()',
                 '--config', str(ROOT / 'pyproject.toml'), '--contract', 'desktop-layers', '--no-cache', '--no-logo'],
                cwd=fixture, capture_output=True, text=True,
            )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('core.model -> application', result.stdout)
        self.assertIn('qt_ui.screen -> gtk_ui', result.stdout)

    def test_graph_rejects_import_routes_through_packages_and_standalone_modules(self):
        fixtures = (
            ('app_qt', 'from composition import builder', {
                'composition': 'from . import bridge',
                'composition.bridge': 'import gi.repository.Gtk',
                'composition.builder': '',
            }, 'app_qt -> composition.builder -> composition -> composition.bridge -> gi.repository.Gtk'),
            ('app_gtk', 'import standalone', {
                'standalone': 'def late():\n    from PySide6.QtCore import Qt',
            }, 'app_gtk -> standalone -> PySide6.QtCore'),
            ('composition', 'from . import builder', {
                'composition.builder': 'import importlib as loader\nloader.import_module("qt_ui.effects")',
            }, 'composition -> composition.builder -> qt_ui.effects'),
            (LAUNCH, 'import standalone', {
                'standalone': 'from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import app_gtk',
            }, 'composition.launch -> standalone -> app_gtk'),
        )
        for start, entry_source, other_sources, expected in fixtures:
            with self.subTest(start=start):
                graph = self.fixture_graph(other_sources | {start: entry_source})
                self.assertEqual(forbidden_path(graph, start, ENTRY_EXCLUSIONS[start]), expected)

    def test_layer_rejects_storage_via_an_allowed_standalone_helper(self):
        graph = self.fixture_graph({
            'qt_ui.screen': 'import paths',
            'paths': 'import db_metering',
            'db_metering': '',
        })
        self.assertEqual(list(layer_violations(graph)), ['qt_ui.screen -> paths -> db_metering'])

    def test_graph_rejects_cycles_containing_type_only_imports(self):
        graph = self.fixture_graph({
            'core': 'from . import service_catalogue',
            'core.service_catalogue': 'from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from . import households',
            'core.households': 'from .service_catalogue import CatalogueService',
        })
        with self.assertRaises(CycleError) as failure:
            explicit_import_order(graph)
        self.assertEqual(set(failure.exception.args[1]), {'core.service_catalogue', 'core.households'})

    @staticmethod
    def fixture_graph(modules):
        return explicit_graph({
            name: (
                Path(name.replace('.', '/')) / '__init__.py'
                if name in {'composition', 'core'} else Path(name.replace('.', '/') + '.py'),
                ast.parse(source),
            )
            for name, source in modules.items()
        })
