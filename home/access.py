"""Return to an ordinary page after login; never replay a mutation. And a limit on new content."""
from functools import wraps

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.utils.translation import gettext

NEW_CONTENT_PER_DAY = 100


def check_new_content(user):
    """Raise ValueError when this account has made too many maps, setups and games today.

    Each can take several megabytes in the database, so without a limit one
    account could fill the server's disk for everybody. Ordinary use is far
    below it. The map program on a PC has only one user, and no limit.
    """
    from .account_security import consume_limit
    if settings.ENFORCE_WRITE_LIMITS and not consume_limit("new-content", user.pk, limit=NEW_CONTENT_PER_DAY, seconds=86400):
        raise ValueError(gettext("Du har laget %(count)s nye kart, startoppsett og partier det siste døgnet. Vent til i morgen før du lager flere.")
                         % {"count": NEW_CONTENT_PER_DAY})


def limits_new_content(back):
    """For a view where every POST makes a new map or setup; ``back`` is where the message is shown."""
    def decorate(view):
        @wraps(view)
        def limited(request, *args, **kwargs):
            if request.method == "POST":
                from django.contrib import messages
                from django.shortcuts import redirect
                try:
                    check_new_content(request.user)
                except ValueError as error:
                    messages.error(request, str(error))
                    return redirect(back)
            return view(request, *args, **kwargs)
        return limited
    return decorate


def login_for_action(destination):
    def decorate(view):
        @wraps(view)
        def protected(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(destination(request, *args, **kwargs))
            return view(request, *args, **kwargs)
        return protected
    return decorate
