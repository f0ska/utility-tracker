import unittest
from pathlib import Path
from unittest.mock import patch

from application.composition import build_desktop_application, build_desktop_workflow


class DefaultCompositionStorageTests(unittest.TestCase):
    def test_default_builders_bind_one_selected_database_path(self):
        selected = Path("selected.sqlite3")
        factory = object()
        with patch("db.init_db") as init, patch("db.connection_factory", return_value=factory) as connections:
            build_desktop_workflow(database=selected)
            build_desktop_application(database=selected)
        self.assertEqual([((selected,), {}), ((selected,), {})], init.call_args_list)
        self.assertEqual([((selected,), {}), ((selected,), {})], connections.call_args_list)
