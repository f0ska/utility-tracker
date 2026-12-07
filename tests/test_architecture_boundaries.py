"""Repository-wide accounting and independent runtime boundary falsifiers."""
import ast
import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path

from adapters.sqlite_metering import SQLiteMetering
from application.metering_storage import MeteringStorage

# Static structural conformance; construction neither connects nor initializes.
SQLITE_STORAGE: MeteringStorage = SQLiteMetering()
ROOT = Path(__file__).resolve().parents[1]
RECORDS = {
    'Household', 'HouseholdManagementRow', 'Supplier', 'SupplierAccount', 'ComponentBinding', 'ServiceBinding',
    'StreamSnapshot', 'MeteringComponentChoice', 'MeteringServiceChoice',
    'MeteredServiceCalculation', 'PreparationMapping', 'PreparationFacts',
}
ERRORS = {'MeteringStorageError', 'MeteringConflictError', 'MeteringUnknownIdentityError'}
OPERATIONS = {
    'list_households', 'list_suppliers', 'list_supplier_accounts', 'list_streams',
    'list_activations', 'list_catalog_choices', 'create_household', 'create_supplier',
    'create_supplier_account', 'create_stream', 'get_household', 'get_supplier',
    'get_service_binding', 'save_service_binding', 'load_preparation_facts', 'commit_preparation',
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
import application.metering_storage
import application.desktop_metering_contract
import application.desktop_metering_workflow
import application.desktop_household_workflow
import application.household_storage
import application.desktop_workflow
assert 'application.composition' not in sys.modules
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_neutral_source_import_ownership(self):
        neutral = ('application.desktop_metering_contract', 'application.desktop_metering_workflow', 'application.metering_storage', 'application.household_storage', 'application.desktop_household_contract', 'application.desktop_household_workflow', 'application.desktop_workflow', 'application.desktop_billing_workflow', 'application.desktop_settings_workflow', 'application.desktop_period_workflow', 'application.desktop_read_workflow')
        for module in neutral:
            path, tree = self.sources[module]
            for node, target, _ in imports(module, path, tree):
                self.assertNotIn(target.split('.')[0], {'adapters', 'db', 'db_metering'}, (module, node.lineno, target))
        path, tree = self.sources['core.metering_records']
        for _, target, _ in imports('core.metering_records', path, tree):
            self.assertNotIn(target.split('.')[0], {'adapters', 'application', 'db', 'db_metering', 'ui', 'qt_ui'})
        path, tree = self.sources['adapters.sqlite_catalog_reader']
        for _, target, _ in imports('adapters.sqlite_catalog_reader', path, tree):
            self.assertTrue(target.startswith('core.') or target in sys.stdlib_module_names, target)

    def test_loader_consumers_and_no_catalog_return_path(self):
        for module in ('adapters.normalized_workflow', 'adapters.sqlite_metering', 'adapters.sqlite_catalog'):
            path, tree = self.sources[module]
            targets = [target for _, target, alias in imports(module, path, tree) if alias.name == 'load_utility_definition']
            self.assertEqual(targets, ['adapters.sqlite_catalog_reader'])
        production = {name: value for name, value in self.sources.items() if not name.startswith('tests')}
        graph = {}
        for module, (path, tree) in production.items():
            edges = set()
            for _, target, alias in imports(module, path, tree):
                if target in production:
                    edges.add(target)
                candidate = target + '.' + alias.name
                if candidate in production:
                    edges.add(candidate)
            graph[module] = edges
        for start in ('adapters.normalized_workflow', 'adapters.sqlite_metering'):
            pending = [start]
            seen = set()
            while pending:
                module = pending.pop()
                if module in seen:
                    continue
                seen.add(module)
                self.assertNotEqual(module, 'adapters.sqlite_catalog', (start, seen))
                pending.extend(graph.get(module, ()))

    def test_complete_moved_symbol_accounting(self):
        # All repository Python files, including tests, are in this population.
        old_owners = {'adapters.sqlite_metering', 'db_metering', 'adapters.sqlite_catalog'}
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
        _, tree = self.sources['application.desktop_metering_workflow']
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Attribute) and node.value.attr == 'storage'
                and isinstance(node.value.value, ast.Name) and node.value.value.id == 'self'}
        self.assertEqual(used, OPERATIONS)
        _, tree = self.sources['application.metering_storage']
        protocol = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'MeteringStorage')
        self.assertEqual({node.name for node in protocol.body if isinstance(node, ast.FunctionDef)}, OPERATIONS)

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
