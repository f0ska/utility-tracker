import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from paths import user_config_dir


class GtkConfigPathTests(TestCase):
    def test_relative_xdg_config_home_uses_home_config(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            with (
                patch('paths.sys.platform', 'linux'),
                patch.dict(os.environ, {'HOME': str(home), 'XDG_CONFIG_HOME': 'config'}),
            ):
                self.assertEqual(home / '.config' / 'utilitytracker', user_config_dir())
