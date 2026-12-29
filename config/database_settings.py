"""Explicit database configuration, without connecting or exposing secrets."""
from pathlib import Path, PurePosixPath

from django.core.exceptions import ImproperlyConfigured


def build_database_settings(environment, base_dir, *, debug):
    engine = environment.get("DJANGO_DATABASE_ENGINE", "sqlite" if debug else "postgresql").lower()
    if engine in {"sqlite", "sqlite3"}:
        if not debug:
            raise ImproperlyConfigured("Offentlig drift krever PostgreSQL; SQLite er bare tillatt ved lokal utvikling.")
        # The map workshop on the PC keeps its maps in its own file (9 December 2026).
        path = environment.get("DJANGO_SQLITE_PATH", "").strip()
        if path and not Path(path).is_absolute():
            raise ImproperlyConfigured("DJANGO_SQLITE_PATH må være en absolutt sti.")
        # Saves that meet each other wait their turn (29 December 2026). SQLite's
        # ordinary transaction asks to write only when it gets that far, and is
        # refused at once if another one was first («database is locked»), however
        # long the waiting time is.
        return {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": Path(path) if path else Path(base_dir) / "db.sqlite3",
                            "OPTIONS": {"timeout": 20, "transaction_mode": "IMMEDIATE"}}}
    if engine != "postgresql":
        raise ImproperlyConfigured("DJANGO_DATABASE_ENGINE må være sqlite eller postgresql.")

    authentication = environment.get("DJANGO_PG_AUTH", "password")
    if authentication not in {"password", "peer"}:
        raise ImproperlyConfigured("DJANGO_PG_AUTH må være password eller peer.")
    socket_host = environment.get("DJANGO_PGHOST", "")
    local_peer = (authentication == "peer" and socket_host.startswith("/")
                  and ".." not in PurePosixPath(socket_host).parts and "\\" not in socket_host)
    if authentication == "peer" and not local_peer:
        raise ImproperlyConfigured("Peer-autentisering krever en lokal, absolutt Unix-sokkelsti i DJANGO_PGHOST.")
    required = ("DJANGO_PGHOST", "DJANGO_PGDATABASE", "DJANGO_PGUSER") + (() if local_peer else ("DJANGO_PGPASSWORD",))
    missing = [key for key in required if not environment.get(key)]
    if missing:
        raise ImproperlyConfigured("PostgreSQL mangler innstillinger: " + ", ".join(missing) + ".")
    try:
        port = int(environment.get("DJANGO_PGPORT", "5432"))
        age = int(environment.get("DJANGO_DB_CONN_MAX_AGE", "60"))
    except (TypeError, ValueError):
        raise ImproperlyConfigured("DJANGO_PGPORT og DJANGO_DB_CONN_MAX_AGE må være heltall.") from None
    if not 1 <= port <= 65535 or not 0 <= age <= 3600:
        raise ImproperlyConfigured("Velg gyldig DJANGO_PGPORT og DJANGO_DB_CONN_MAX_AGE mellom 0 og 3600 sekunder.")

    sslmode = environment.get("DJANGO_PGSSLMODE", "disable" if local_peer else "verify-full")
    allowed = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
    if sslmode not in allowed:
        raise ImproperlyConfigured("DJANGO_PGSSLMODE er ugyldig.")
    if not debug and not local_peer and sslmode not in {"require", "verify-ca", "verify-full"}:
        raise ImproperlyConfigured("PostgreSQL i offentlig drift krever kryptering; bruk helst DJANGO_PGSSLMODE=verify-full.")
    options = {"sslmode": sslmode, "connect_timeout": 5}
    if environment.get("DJANGO_PGSSLROOTCERT"):
        options["sslrootcert"] = environment["DJANGO_PGSSLROOTCERT"]
    return {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": environment["DJANGO_PGDATABASE"],
        "USER": environment["DJANGO_PGUSER"],
        "PASSWORD": "" if local_peer else environment["DJANGO_PGPASSWORD"],
        "HOST": environment["DJANGO_PGHOST"],
        "PORT": port,
        "CONN_MAX_AGE": age,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": options,
    }}
