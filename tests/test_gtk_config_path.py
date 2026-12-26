import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from paths import (
    legacy_database_candidates,
    user_config_dir,
    user_data_dir,
    user_state_dir,
)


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

    def test_packaged_windows_build_requires_an_absolute_application_data_folder(self):
        roaming = 'C:\\Users\\home\\AppData\\Roaming'
        with TemporaryDirectory() as home, patch('paths.sys.platform', 'win32'):
            for packaged in (False, True):
                for value in (None, '', 'AppData', roaming):
                    with (
                        self.subTest(packaged=packaged, value=value), patch.dict(os.environ, {'HOME': home}),
                        patch('paths.sys.frozen', packaged, create=True),
                    ):
                        os.environ.pop('APPDATA', None)
                        if value is not None:
                            os.environ['APPDATA'] = value
                        if packaged and value != roaming:
                            for directory in (user_data_dir, user_config_dir):
                                with self.assertRaisesRegex(OSError, 'APPDATA'):
                                    directory()
                        else:
                            self.assertEqual(os.path.join(value or home, 'utilitytracker'), user_data_dir())

    def test_state_folder_does_not_depend_on_the_working_directory(self):
        local, roaming = 'C:\\Users\\home\\AppData\\Local', 'C:\\Users\\home\\AppData\\Roaming'
        with TemporaryDirectory() as home:
            for platform, folders, expected in (
                ('win32', {'LOCALAPPDATA': local, 'APPDATA': roaming}, local),
                ('win32', {'LOCALAPPDATA': 'Local', 'APPDATA': roaming}, roaming),
                ('win32', {'LOCALAPPDATA': 'C:Local', 'APPDATA': 'Roaming'}, home),
                ('linux', {'XDG_STATE_HOME': home + '/state'}, home + '/state'),
                ('linux', {'XDG_STATE_HOME': 'state'}, home + '/.local/state'),
            ):
                with (
                    self.subTest(platform=platform, folders=folders), patch('paths.sys.platform', platform),
                    patch.dict(os.environ, {'HOME': home, **folders}),
                ):
                    self.assertEqual(os.path.join(expected, 'utilitytracker'), user_state_dir())
