"""Host-serial parent supervisor and a bounded child process for each job."""
import json
import os
from pathlib import Path
from queue import Queue, Empty
import subprocess
import sys
import threading
import time

from django.conf import settings
from django.db import close_old_connections, connections
from django.utils.translation import gettext_lazy

from .map_job_lock import host_lease, lock_path
from .map_jobs import claim_next_job, cleanup_jobs, fail_job
from .worker_health import write_heartbeat as _write_heartbeat

WORKER_HELP = gettext_lazy("Behandler køen for kartberegninger uten å blokkere nettsiden.")
INTERVAL_HELP = gettext_lazy("Sekunder mellom kontroller av kartkøen (1–60).")
ONCE_HELP = gettext_lazy("Behandle høyst én kartjobb og avslutt.")
INTERVAL_ERROR = gettext_lazy("Intervallet må være mellom ett og seksti sekunder.")
WORKER_STOPPED = gettext_lazy("Kartarbeideren er stoppet.")


def heartbeat_path():
    value = getattr(settings, "MAP_WORKER_HEARTBEAT_PATH", "")
    return Path(value) if value else lock_path().with_name("map-worker-heartbeat")


def write_heartbeat():
    _write_heartbeat(heartbeat_path())


def child_environment(timeout):
    environment = os.environ.copy()
    # Pass settings through the child's private environment, never arguments,
    # files or logs. Isolated tests can therefore use a separate database.
    environment["ENVOYATLAS_MAP_JOB_DATABASE"] = json.dumps(connections["default"].settings_dict, default=str)
    environment["DJANGO_MEDIA_ROOT"] = str(settings.MEDIA_ROOT)
    environment["ENVOYATLAS_MAP_JOB_LOCK"] = str(lock_path())
    environment["ENVOYATLAS_MAP_JOB_TIMEOUT"] = str(timeout)
    return environment


def supervise_job(job):
    """The caller holds parent lane 0 until the child is killed and reaped."""
    timeout = max(1, int(getattr(settings, "MAP_JOB_TIMEOUT_SECONDS", 120)))
    environment = child_environment(timeout)
    process = None
    try:
        process = subprocess.Popen([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "run_map_job_child",
            str(job.pk), str(job.claim_token)], cwd=settings.BASE_DIR, env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        ready = Queue(maxsize=1)
        def read_ready():
            ready.put(process.stdout.readline())
        threading.Thread(target=read_ready, daemon=True).start()
        started = time.monotonic()
        while True:
            write_heartbeat()
            try:
                line = ready.get(timeout=.25)
                break
            except Empty:
                if process.poll() is not None or time.monotonic() - started > min(timeout, 30):
                    raise subprocess.TimeoutExpired("map-job-start", timeout)
        if line.strip() != "READY":
            raise OSError
        # Child owns byte 1 before permission arrives. EOF makes it stop if
        # the parent exits during startup, before any heavy computation.
        process.stdin.write("START\n")
        process.stdin.flush()
        process.stdin.close()
        while process.poll() is None:
            if time.monotonic() - started > timeout:
                raise subprocess.TimeoutExpired("map-job", timeout)
            write_heartbeat()
            time.sleep(.25)
        fail_job(job.pk, job.claim_token, "worker_error" if process.returncode else "interrupted")
    except subprocess.TimeoutExpired:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()
        fail_job(job.pk, job.claim_token, "timeout")
    except (OSError, ValueError):
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()
        fail_job(job.pk, job.claim_token, "worker_error")
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout):
                if stream is not None and not stream.closed:
                    stream.close()


def supervise_layout(pk):
    """Draw one stored map picture in a child process (stored_layout_queue.py).

    The same start handshake and host lease as a map job; the child stores
    the result itself. A child that fails or runs too long is stopped, and the
    picture is tried again a few times.
    """
    from .stored_layout_queue import finish_layout_attempt, layout_timeout
    timeout = layout_timeout()
    process, error = None, None
    try:
        process = subprocess.Popen([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "run_map_layout_child",
            str(pk)], cwd=settings.BASE_DIR, env=child_environment(timeout),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        ready = Queue(maxsize=1)
        threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True).start()
        started = time.monotonic()
        while True:
            write_heartbeat()
            try:
                line = ready.get(timeout=.25)
                break
            except Empty:
                if process.poll() is not None or time.monotonic() - started > min(timeout, 30):
                    raise subprocess.TimeoutExpired("map-layout-start", timeout)
        if line.strip() != "READY":
            raise OSError
        process.stdin.write("START\n")
        process.stdin.flush()
        process.stdin.close()
        while process.poll() is None:
            if time.monotonic() - started > timeout:
                raise subprocess.TimeoutExpired("map-layout", timeout)
            write_heartbeat()
            time.sleep(.25)
    except subprocess.TimeoutExpired:
        error = "timeout"
    except (OSError, ValueError):
        error = "worker_error"
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout):
                if stream is not None and not stream.closed:
                    stream.close()
    # A picture the child did not store (still marked as being drawn) failed.
    finish_layout_attempt(pk, error)


def worker_tick():
    from .stored_layout_queue import claim_layout, tidy_layouts
    close_old_connections()
    write_heartbeat()
    cleanup_jobs()
    tidy_layouts()
    with host_lease() as acquired:
        if not acquired:
            return False
        # Map pictures first: players and lobbies wait for them.
        layout = claim_layout()
        if layout is not None:
            supervise_layout(layout)
            write_heartbeat()
            return True
        job = claim_next_job()
        if job is None:
            return False
        supervise_job(job)
        write_heartbeat()
        return True
