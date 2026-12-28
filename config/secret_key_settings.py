"""Parse explicit key-rotation configuration without disclosing key material."""
import json

from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.debug import sensitive_variables


@sensitive_variables()
def build_secret_key_fallbacks(environment):
    """Keep exact previous keys, in order, for Django and encrypted app data.

    Legacy keys may be weaker than a new primary key. They remain accepted
    here so rotation does not silently invalidate saved devices/recovery data;
    Django's deployment checks continue to report weak fallback keys.
    """
    message = "DJANGO_SECRET_KEY_FALLBACKS must be a JSON list of at most three distinct, non-empty secret keys."
    raw = environment.get("DJANGO_SECRET_KEY_FALLBACKS", "[]")
    if not isinstance(raw, str) or len(raw) > 16384:
        raise ImproperlyConfigured(message)
    try:
        fallbacks = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise ImproperlyConfigured(message) from None
    if (not isinstance(fallbacks, list) or len(fallbacks) > 3
            or any(not isinstance(key, str) or not key.strip() or len(key) > 4096 for key in fallbacks)
            or len(set(fallbacks)) != len(fallbacks)):
        raise ImproperlyConfigured(message)
    return fallbacks
