"""Conservative beta limits, shared by web and foreground workers."""
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


def build_runtime_settings(environment, base_dir, *, debug):
    def integer(name, default, minimum, maximum):
        try:
            value = int(environment.get(name, default))
        except (TypeError, ValueError):
            raise ImproperlyConfigured(f"{name} må være et heltall.") from None
        if not minimum <= value <= maximum:
            raise ImproperlyConfigured(f"{name} må være mellom {minimum} og {maximum}.")
        return value

    enabled = environment.get("DJANGO_MAP_JOBS_ENABLED", "0" if debug else "1") == "1"
    if not debug and not enabled:
        raise ImproperlyConfigured("Offentlig drift krever DJANGO_MAP_JOBS_ENABLED=1.")
    lock = Path(environment.get("DJANGO_MAP_HEAVY_LOCK_PATH") or Path(base_dir) / "secrets" / "map-heavy.lock")
    if not debug and not lock.is_absolute():
        raise ImproperlyConfigured("DJANGO_MAP_HEAVY_LOCK_PATH må være absolutt.")
    return {
        "MAP_JOBS_ENABLED": enabled,
        "MAP_JOB_LOCK_PATH": lock,
        "MAP_JOB_TIMEOUT_SECONDS": integer("DJANGO_MAP_JOB_TIMEOUT_SECONDS", 120, 10, 600),
        "MAP_JOB_MAX_WAITING": integer("DJANGO_MAP_JOB_MAX_WAITING", 8, 1, 64),
        "MAP_JOB_MAX_PER_USER": integer("DJANGO_MAP_JOB_MAX_PER_USER", 2, 1, 8),
        "MAP_JOB_TTL_HOURS": integer("DJANGO_MAP_JOB_TTL_HOURS", 24, 1, 168),
        "MAP_WORKER_HEARTBEAT_PATH": environment.get("ENVOYATLAS_MAP_HEARTBEAT", ""),
        "GAME_WORKER_HEARTBEAT_PATH": environment.get("ENVOYATLAS_GAME_HEARTBEAT", ""),
        "MEDIA_QUOTA_BYTES": integer("DJANGO_MEDIA_QUOTA_MIB", 5120, 50, 1048576) * 1024 * 1024,
        "USER_MEDIA_QUOTA_BYTES": integer("DJANGO_USER_MEDIA_QUOTA_MIB", 256, 8, 1048576) * 1024 * 1024,
        "REGISTRATIONS_PER_HOUR": integer("DJANGO_REGISTRATIONS_PER_HOUR", 20, 1, 1000),
        "SYSTEM_EMAILS_PER_HOUR": integer("DJANGO_SYSTEM_EMAILS_PER_HOUR", 120, 10, 10000),
        "SYSTEM_EMAILS_PER_RECIPIENT_HOUR": integer("DJANGO_SYSTEM_EMAILS_PER_RECIPIENT_HOUR", 12, 3, 500),
        "CHAT_MESSAGES_PER_MINUTE": integer("DJANGO_CHAT_MESSAGES_PER_MINUTE", 30, 1, 120),
        "WRITE_REQUESTS_PER_MINUTE": integer("DJANGO_WRITE_REQUESTS_PER_MINUTE", 120, 30, 600),
        "ENFORCE_WRITE_LIMITS": not debug,
        "SITE_BETA": environment.get("DJANGO_SITE_BETA", "0") == "1",
        "TRUSTED_PROXY_CIDRS": [item.strip() for item in environment.get("DJANGO_TRUSTED_PROXY_CIDRS", "").split(",") if item.strip()],
    }
