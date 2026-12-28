"""Log slow or memory-hungry requests by route name (15 December 2026).

The access log deliberately has no paths, so a page that stalled the site
could not be identified afterwards. This logs the route's name only, never the
address, query, IDs or the user: enough to find a heavy page, nothing private.
"""
import logging
import os
import time

from django.conf import settings

logger = logging.getLogger("home.slow_requests")


def resident_mib():
    """This process's resident memory in MiB, or None where /proc is missing."""
    try:
        with open("/proc/self/statm", encoding="ascii") as stream:
            return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    except (OSError, ValueError, IndexError, AttributeError):
        return None


class SlowRequestLogMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        before = resident_mib()
        started = time.monotonic()
        response = self.get_response(request)
        seconds = time.monotonic() - started
        after = resident_mib()
        growth = after - before if before is not None and after is not None else 0
        if (seconds >= getattr(settings, "SLOW_REQUEST_SECONDS", 5) or
                growth >= getattr(settings, "SLOW_REQUEST_GROWTH_MIB", 100)):
            match = getattr(request, "resolver_match", None)
            logger.warning("Slow request: route=%s method=%s status=%s seconds=%.1f resident=%s MiB growth=%s MiB",
                           match.view_name if match else "unresolved", request.method,
                           getattr(response, "status_code", "?"), seconds,
                           after if after is not None else "?", growth)
        return response
