"""Administrasjon → Lenker til fellesskapet: Discord, YouTube, TikTok, X and Reddit."""
from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_http_methods

from .community_links import MAX_URL, PLATFORMS, clean_link, community_links, save_community_links
from .moderation_views import administrator


class CommunityLinksForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field, name, _hosts, example in PLATFORMS:
            self.fields[field] = forms.CharField(
                label=name, max_length=MAX_URL, required=False,
                widget=forms.URLInput(attrs={"placeholder": example, "inputmode": "url", "autocomplete": "off"}))

    def clean(self):
        cleaned = super().clean()
        for field, *_ in PLATFORMS:
            try:
                cleaned[field] = clean_link(field, cleaned.get(field, ""))
            except ValidationError as error:
                self.add_error(field, error.messages)
        return cleaned


class SubstituteChannelForm(forms.Form):
    """The Discord channel where parties ask for substitutes (home/substitutes.py)."""
    discord_substitute_channel = forms.RegexField(
        label=gettext_lazy('Kanal-ID for «looking-for-substitute»'), regex=r"^[0-9]{17,20}$", required=False, max_length=20,
        error_messages={"invalid": gettext_lazy('Kanal-ID-en er et tall med 17–20 sifre. Høyreklikk kanalen i Discord og velg «Kopier kanal-ID».')},
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off", "placeholder": "123456789012345678"}))


def _save_substitute_channel(actor, value):
    from .site_email import email_configuration
    from .support_models import SiteEmailConfiguration
    with transaction.atomic():
        row = SiteEmailConfiguration.objects.select_for_update().filter(pk=1).first()
        if row is None:
            current = email_configuration()
            row = SiteEmailConfiguration(site_name=current.site_name, from_email=current.from_email or "",
                                         from_name=current.from_name or "")
        row.discord_substitute_channel = value
        row.updated_by = actor
        row.save()


@administrator
@require_http_methods(["GET", "POST"])
def moderation_community_links(request):
    from .site_email import email_configuration
    config = email_configuration()
    initial = {field: getattr(config, field, "") for field, *_ in PLATFORMS}
    channel_form = SubstituteChannelForm(request.POST if request.POST.get("action") == "substitute_channel" else None,
                                         initial={"discord_substitute_channel": getattr(config, "discord_substitute_channel", "")})
    if request.method == "POST" and request.POST.get("action") == "substitute_channel":
        if channel_form.is_valid():
            value = channel_form.cleaned_data["discord_substitute_channel"] or ""
            _save_substitute_channel(request.user, value)
            messages.success(request, gettext('Kanalen for innbyttere er lagret.') if value else
                             gettext('Kanalen for innbyttere er fjernet. Partier lyses ikke ut på Discord.'))
            return redirect("moderation_community_links")
        return render(request, "home/moderation_community_links.html",
                      {"form": CommunityLinksForm(initial=initial), "channel_form": channel_form, "current": community_links(config)}, status=400)
    form = CommunityLinksForm(request.POST or None, initial=initial)
    if request.method == "POST":
        if form.is_valid():
            saved = save_community_links(request.user, form.cleaned_data)
            count = sum(1 for url in saved.values() if url)
            messages.success(request, gettext('Lenkene er lagret. Nederst på alle sider og på Om-siden vises nå %(count)s av 5.')
                             % {"count": count})
            return redirect("moderation_community_links")
        return render(request, "home/moderation_community_links.html",
                      {"form": form, "channel_form": channel_form, "current": community_links(config)}, status=400)
    return render(request, "home/moderation_community_links.html", {"form": form, "channel_form": channel_form, "current": community_links(config)})
