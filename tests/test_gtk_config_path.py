import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from paths import legacy_database_candidates, user_config_dir, user_data_dir


class GtkConfigPathTests(TestCase):
    def test_relative_xdg_config_home_uses_home_config(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            with (
                patch('paths.sys.platform', 'linux'),
                patch.dict(os.environ, {'HOME': str(home), 'XDG_CONFIG_HOME': 'config'}),
            ):
                self.assertEqual(home / '.config' / 'utilitytracker', user_config_dir())

    def test_relative_xdg_data_home_uses_home_data_and_stays_protected(self):
        with TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            with (
                patch('paths.sys.platform', 'linux'),
                patch.dict(os.environ, {'HOME': str(home), 'XDG_DATA_HOME': 'data'}),
            ):
                self.assertEqual(str(home / '.local/share/utilitytracker'), user_data_dir())
                self.assertIn(home / '.local/share/utilitytracker/utility_tracker.db', legacy_database_candidates())
