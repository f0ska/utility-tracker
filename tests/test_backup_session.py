"""Order of backup and Drive work, and its cancellation when a desktop closes."""
import unittest
from queue import SimpleQueue
from threading import Event
from unittest.mock import Mock, patch

from application.backups import BackupError
from composition.backup_session import BackupSession


class BackupSessionTests(unittest.TestCase):
    def setUp(self):
        self.calls = SimpleQueue()
        self.cancellation = Event()

    def session(self, **options):
        session = BackupSession(post=self.calls.put, cancellation=self.cancellation, **options)
        self.addCleanup(session.close)
        return session

    def dispatch(self):
        """Run the next call posted to the main loop."""
        self.calls.get(timeout=5)()

    def test_automatic_drive_copies_follow_the_monthly_backup_whatever_its_outcome(self):
        for failure in (None, BackupError("no space")):
            with self.subTest(failure=failure), patch("composition.backup_session.DriveSession") as drive:
                session = self.session(drive_workflow=Mock())
                self.assertIsNone(session.drive)
                workflow = Mock()
                workflow.run_monthly.side_effect = failure and [failure]
                session.start(workflow)
                drive.return_value.start_automatic.assert_not_called()
                if failure is None:
                    self.dispatch()
                else:
                    with self.assertLogs("utilitytracker.backups", "WARNING"):
                        self.dispatch()
                drive.return_value.start_automatic.assert_called_once_with()
                self.assertEqual(failure and "no space", session.startup_error)

    def test_views_learn_about_an_inventory_changed_elsewhere(self):
        session = self.session()
        origin, other, closed = Mock(), Mock(), Mock()
        for view in (origin, other, closed):
            session.attach(view)
        session.detach(closed)
        rejected = Mock()
        session.submit(lambda: "result", completed := Mock(), self.fail, origin=origin)
        session.submit(self.fail, self.fail, rejected)
        self.assertIsInstance(rejected.call_args.args[0], BackupError)
        self.dispatch()
        completed.assert_called_once_with("result")
        for view, changed in ((origin, False), (other, True)):
            self.assertEqual(
                [((True,), {"inventory_changed": False}), ((False,), {"inventory_changed": changed})],
                view.backup_state_changed.call_args_list,
            )
        closed.backup_state_changed.assert_not_called()

    def test_shutdown_cancels_work_and_reports_when_the_worker_has_stopped(self):
        session = self.session()
        started, stopped, idle = Event(), Event(), Mock()

        def operation():
            started.set()
            if self.cancellation.wait(5):
                stopped.set()

        session.submit(operation, self.fail, self.fail)
        self.assertTrue(started.wait(5))
        session.begin_shutdown(idle)
        idle.assert_not_called()
        self.dispatch()
        idle.assert_called_once_with()
        self.assertTrue(stopped.is_set())
        rejected = Mock()
        session.submit(self.fail, self.fail, rejected)
        rejected.assert_called_once()

    def test_close_waits_for_the_worker_without_a_main_loop(self):
        session = self.session()
        started, finished = Event(), Event()

        def operation():
            started.set()
            self.cancellation.wait(5)
            finished.set()

        session.submit(operation, self.fail, self.fail)
        self.assertTrue(started.wait(5))
        session.close()
        self.assertTrue(finished.is_set())
        idle = Mock()
        self.session().begin_shutdown(idle)
        idle.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
