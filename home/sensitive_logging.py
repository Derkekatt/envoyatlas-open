"""Keep access-log diagnostics without recording secret account links."""
import logging
import re
from urllib.parse import unquote


REDACTED = "[REDACTED]"
_SLASH = r"(?:/|%2f)"
_SEGMENT = r'''(?:(?!/|%2f|[?&#\s"']).)+'''
_ACCOUNT_SECRET = re.compile(
    rf"({_SLASH}accounts{_SLASH}(?:email{_SLASH}confirm{_SLASH}|"
    rf"password{_SLASH}reset{_SLASH}{_SEGMENT}{_SLASH}))({_SEGMENT})",
    re.IGNORECASE,
)
_QUERY_VALUE = re.compile(r'''([?&])([^=&?\s"']+)=([^&#\s"']*)''')
_SECRET_QUERY_FIELDS = frozenset({"code", "token", "password"})


def redact_sensitive_urls(message):
    def account_secret(match):
        # Django replaces a reset token with this public, fixed route marker
        # after placing the real token in the session.
        if match.group(2).lower() == "set-password":
            return match.group(0)
        return match.group(1) + REDACTED

    def query_value(match):
        key = unquote(match.group(2)).casefold()
        value = REDACTED if key in _SECRET_QUERY_FIELDS else match.group(3)
        return match.group(1) + match.group(2) + "=" + value

    return _QUERY_VALUE.sub(query_value, _ACCOUNT_SECRET.sub(account_secret, message))


class SensitiveURLFilter(logging.Filter):
    """Sanitise the formatted message, never the live request or URL itself."""

    def filter(self, record):
        message = record.getMessage()
        safe_message = redact_sensitive_urls(message)
        if safe_message != message:
            record.msg = safe_message
            record.args = ()
        return True
