"""Private visual preference; never part of a map or a party snapshot."""
from django.utils.translation import gettext, gettext_lazy
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from .social_models import Profile


class ThemeForm(forms.Form):
    dark_mode = forms.BooleanField(required=False)


@login_required
@require_POST
def update_theme(request):
    form = ThemeForm(request.POST)
    if form.is_valid():
        Profile.objects.get_or_create(user=request.user)
        # Update only this column, preserving concurrently edited profile data.
        Profile.objects.filter(user=request.user).update(dark_mode=form.cleaned_data["dark_mode"])
        messages.success(request, gettext('Visningsinnstillingen er lagret.'))
    return redirect("account")
