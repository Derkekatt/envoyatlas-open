"""Redirect retired authenticator-app URLs to administrator email 2FA."""
from django.utils.translation import gettext, gettext_lazy
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .two_factor import requires_two_factor


def _redirect(request, target):
    if not requires_two_factor(request.user):
        return HttpResponseForbidden(gettext('2FA er bare for administratorkontoer. Vanlige spillere logger inn med passord.'))
    return redirect(target)


@login_required
@never_cache
@sensitive_post_parameters("current_password", "code")
@require_http_methods(["GET", "POST"])
def setup(request):
    return _redirect(request, "account_email_two_factor")


@login_required
@never_cache
@sensitive_post_parameters("current_password", "code")
@require_http_methods(["GET", "POST"])
def challenge(request):
    return _redirect(request, "account_email_two_factor_verify")


@login_required
@never_cache
@sensitive_post_parameters("current_password", "code")
@require_http_methods(["GET", "POST"])
def recovery(request):
    return _redirect(request, "account_email_two_factor")
