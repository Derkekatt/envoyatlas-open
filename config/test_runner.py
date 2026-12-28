"""A faster and tidier way to run the tests. The running site never uses this.

    manage.py test home --testrunner config.test_runner.FastTestRunner --parallel 6

- Passwords are hashed slowly on purpose, and the tests make thousands of
  throwaway ones. Here a new test password gets a fast hash. The real hashers
  stay in the list, so checking a real hash still works.
- Uploaded test pictures go to a temporary folder that is removed afterwards,
  not to the project's own media folder.
- The maths libraries get one thread per process, because the parallel
  processes already use the cores.
- Linux with Python 3.14 starts processes with "forkserver", which Django 5.2
  does not set up: the workers fail at once, new ones are started and the run
  never ends. The tests use "fork" there. Windows keeps "spawn".
"""
import multiprocessing
import os
import tempfile

from django.test.runner import DiscoverRunner, ParallelTestSuite

FAST = "django.contrib.auth.hashers.MD5PasswordHasher"


def use_test_settings():
    """Before django.setup(), or before the first test: nothing has read these yet."""
    from django.conf import settings
    settings.PASSWORD_HASHERS = [FAST, *(item for item in settings.PASSWORD_HASHERS if item != FAST)]
    settings.MEDIA_ROOT = os.environ["ENVOYATLAS_TEST_MEDIA"]


class FastParallelTestSuite(ParallelTestSuite):
    # Windows starts each worker from nothing, so the choices are made again there.
    process_setup = use_test_settings


class FastTestRunner(DiscoverRunner):
    parallel_test_suite = FastParallelTestSuite

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        if self.parallel > 1:
            for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OPENCV_FOR_THREADS_NUM"):
                os.environ[name] = "1"  # inherited by the workers
            if multiprocessing.get_start_method() == "forkserver":
                multiprocessing.set_start_method("fork", force=True)

    def setup_test_environment(self, **options):
        self.media = tempfile.TemporaryDirectory(prefix="envoyatlas-test-media-", ignore_cleanup_errors=True)
        os.environ["ENVOYATLAS_TEST_MEDIA"] = self.media.name
        use_test_settings()
        super().setup_test_environment(**options)

    def teardown_test_environment(self, **options):
        super().teardown_test_environment(**options)
        self.media.cleanup()
