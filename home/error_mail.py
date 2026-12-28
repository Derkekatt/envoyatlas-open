"""Short error e-mails to the site's administrators, never a flood.

Django's own error e-mail carries the request's cookies, headers, settings and
local variables. These e-mails say only what failed, where in the code, and
which page: enough to start looking, and safe to keep in an ordinary inbox.
"""
from collections import deque
import threading
import time
import traceback

from django.utils.log import AdminEmailHandler

from .sensitive_logging import redact_sensitive_urls


class ThrottledAdminEmailHandler(AdminEmailHandler):
    """At most a few e-mails per hour per process; the same error once an hour.

    A failing database or a broken release can raise the same error on every
    request. The first e-mails explain the problem; the rest would bury the
    inbox and use up the mailbox's sending limit.
    """
    limit_per_hour = 5
    window = 3600

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = threading.Lock()
        self._sent = deque()
        self._recent = {}

    @staticmethod
    def signature(record):
        kind = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ""
        return record.name, kind, redact_sensitive_urls(record.getMessage())[:300]

    def allow(self, record, now=None):
        now = time.monotonic() if now is None else now
        key = self.signature(record)
        with self._lock:
            while self._sent and now - self._sent[0] >= self.window:
                self._sent.popleft()
            for old in [old for old, moment in self._recent.items() if now - moment >= self.window]:
                del self._recent[old]
            if key in self._recent or len(self._sent) >= self.limit_per_hour:
                return False
            self._recent[key] = now
            self._sent.append(now)
            return True

    def emit(self, record):
        if not self.allow(record):
            return
        message = redact_sensitive_urls(record.getMessage())
        lines = [message, "", "Logger: " + record.name]
        request = getattr(record, "request", None)
        if request is not None:
            lines.append("Request: " + redact_sensitive_urls(f"{request.method} {request.path}"))
        if record.exc_info:
            # File, line and code only: no local variables, cookies or settings.
            lines += ["", redact_sensitive_urls("".join(traceback.format_exception(*record.exc_info)))]
        self.send_mail(self.format_subject(record.levelname + ": " + message), "\n".join(lines), fail_silently=True)
