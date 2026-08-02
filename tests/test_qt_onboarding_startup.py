import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import qt_app


class FakeApplication:
    def __init__(self):
        self.aboutToQuit = MagicMock()

    def setWindowIcon(self, icon):
        pass

    def exec(self):
        return 0

    def quit(self):
        pass


class FakeWizard:
    instances = []

    def __init__(self, workflow, on_complete, on_cancel):
        self.workflow = workflow
        self.on_complete = on_complete
        self.on_cancel = on_cancel
        self.shown = False
        FakeWizard.instances.append(self)

    def show(self):
        self.shown = True

    def close(self):
        pass


class QtOnboardingStartupTests(unittest.TestCase):
    def setUp(self):
        FakeWizard.instances = []

    def test_absent_target_shows_wizard_before_storage_or_dashboard(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            application = FakeApplication()
            with patch("qt_app.packaged_qt_database_path", return_value=target), patch(
                "qt_app.create_qt_application", return_value=application
            ), patch("qt_app.QApplication", FakeApplication), patch(
                "qt_app.QtInitialConfiguration", FakeWizard
            ), patch("qt_app.open_packaged_qt_database") as storage, patch(
                "qt_app.build_desktop_application"
            ) as build:
                self.assertEqual(0, qt_app.main([]))
            self.assertEqual(1, len(FakeWizard.instances))
            self.assertTrue(FakeWizard.instances[0].shown)
            storage.assert_not_called()
            build.assert_not_called()

    def test_cancel_does_not_open_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            application = FakeApplication()
            with patch("qt_app.packaged_qt_database_path", return_value=target), patch(
                "qt_app.create_qt_application", return_value=application
            ), patch("qt_app.QApplication", FakeApplication), patch(
                "qt_app.QtInitialConfiguration", FakeWizard
            ), patch("qt_app.open_packaged_qt_database") as storage:
                qt_app.main([])
                FakeWizard.instances[0].on_cancel()
            storage.assert_not_called()

    def test_completion_retains_context_until_shutdown_then_exits_once(self):
        application = FakeApplication()
        runtime = MagicMock(connection_factory="connections")
        context = MagicMock()
        context.__enter__.return_value = runtime
        shell = MagicMock()
        owner = qt_app._OnboardingRuntimeOwner(
            application,
            lambda: context,
            lambda connections: MagicMock(workflows="workflows"),
            lambda workflows: shell,
        )
        self.assertIs(shell, owner.start())
        context.__enter__.assert_called_once_with()
        context.__exit__.assert_not_called()
        shell.show.assert_called_once_with()
        self.assertIs(owner, application._onboarding_runtime_owner)
        self.assertIs(shell, application._onboarding_shell)
        callback = application.aboutToQuit.connect.call_args.args[0]
        callback()
        callback()
        context.__exit__.assert_called_once_with(None, None, None)

    def test_completion_failures_exit_once_without_shutdown_leak(self):
        for failure in ("builder", "shell", "show"):
            with self.subTest(failure=failure):
                application = FakeApplication()
                runtime = MagicMock(connection_factory="connections")
                context = MagicMock()
                context.__enter__.return_value = runtime
                builder = MagicMock(return_value=MagicMock(workflows="workflows"))
                shell = MagicMock()
                shell_factory = MagicMock(return_value=shell)
                if failure == "builder":
                    builder.side_effect = RuntimeError("builder failed")
                elif failure == "shell":
                    shell_factory.side_effect = RuntimeError("shell failed")
                else:
                    shell.show.side_effect = RuntimeError("show failed")
                owner = qt_app._OnboardingRuntimeOwner(
                    application, lambda: context, builder, shell_factory,
                )
                with self.assertRaisesRegex(RuntimeError, "failed"):
                    owner.start()
                owner.close()
                context.__exit__.assert_called_once_with(None, None, None)
                application.aboutToQuit.connect.assert_not_called()
                self.assertFalse(hasattr(application, "_onboarding_shell"))
