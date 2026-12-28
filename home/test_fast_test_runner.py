"""config/test_runner.py: the parallel run must also start on Linux with Python 3.14."""
from unittest.mock import patch

from django.test import SimpleTestCase

from config import test_runner


class FastTestRunnerStartTests(SimpleTestCase):
    def started_with(self, method, parallel):
        with (patch.dict("os.environ"), patch.object(test_runner.multiprocessing, "get_start_method", return_value=method),
              patch.object(test_runner.multiprocessing, "set_start_method") as change):
            test_runner.FastTestRunner(parallel=parallel)
        return change

    def test_forkserver_is_replaced_because_django_does_not_set_its_workers_up(self):
        self.started_with("forkserver", 4).assert_called_once_with("fork", force=True)

    def test_other_ways_to_start_and_serial_runs_are_left_alone(self):
        for method, parallel in (("spawn", 4), ("fork", 4), ("forkserver", 1)):
            with self.subTest(method=method, parallel=parallel):
                self.started_with(method, parallel).assert_not_called()
