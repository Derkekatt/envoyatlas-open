"""Return to an ordinary page after login; never replay a mutation."""
from functools import wraps

from django.contrib.auth.views import redirect_to_login


def login_for_action(destination):
    def decorate(view):
        @wraps(view)
        def protected(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(destination(request, *args, **kwargs))
            return view(request, *args, **kwargs)
        return protected
    return decorate
