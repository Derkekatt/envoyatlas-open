"""Strict loopback checks shared by startup and the temporary local test gate."""
from ipaddress import ip_address
from urllib.parse import urlsplit


def is_loopback_address(value):
    """Check the actual peer IP; never resolve names or forwarded headers."""
    if not isinstance(value, str) or not value or "%" in value:
        return False
    try:
        return ip_address(value).is_loopback
    except ValueError:
        return False


def is_loopback_host(value):
    if not isinstance(value, str) or not value:
        return False
    if value.lower() == "localhost":
        return True
    # Django's ALLOWED_HOSTS uses brackets for an IPv6 literal.
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
        if ":" not in value:
            return False
    return is_loopback_address(value)


def is_loopback_authority(value):
    """Validate a request Host including an optional port and IPv6 brackets."""
    if not isinstance(value, str) or not value or any(char.isspace() for char in value):
        return False
    try:
        parsed = urlsplit("//" + value)
        # Accessing port also rejects malformed and out-of-range port values.
        parsed.port
        return bool(parsed.netloc == value and not parsed.path and not parsed.query
            and not parsed.fragment and parsed.username is None and parsed.password is None
            and is_loopback_host(parsed.hostname))
    except ValueError:
        return False


def local_admin_settings_safe(debug, allowed_hosts, account_site_url):
    """Fail closed even if settings are changed after the initial import."""
    if debug is not True or not allowed_hosts or isinstance(allowed_hosts, str):
        return False
    if not all(is_loopback_host(host) for host in allowed_hosts):
        return False
    if not isinstance(account_site_url, str) or any(char.isspace() for char in account_site_url):
        return False
    try:
        parsed = urlsplit(account_site_url)
        parsed.port
        return bool(parsed.scheme in {"http", "https"}
            and parsed.username is None and parsed.password is None
            and is_loopback_host(parsed.hostname))
    except ValueError:
        return False
