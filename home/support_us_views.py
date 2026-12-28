"""Administrasjon → Støtt oss: the Buy Me a Coffee link and thanking supporters."""
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_http_methods
from urllib.parse import urlencode

from .cosmetics import CosmeticError
from .moderation_views import administrator
from .support_us import MAX_URL, clean_support_url, save_support_url, supporters, support_url, thank, unthank


class SupportLinkForm(forms.Form):
    url = forms.CharField(label=gettext_lazy('Lenke til siden din på Buy Me a Coffee'), max_length=MAX_URL, required=False,
                          widget=forms.URLInput(attrs={"placeholder": "https://buymeacoffee.com/…", "inputmode": "url"}),
                          help_text=gettext_lazy('Når lenken er lagret, vises «Støtt oss» i menyen. Tøm feltet og lagre for å skjule knappen igjen.'))

    def clean_url(self):
        try:
            return clean_support_url(self.cleaned_data.get("url", ""))
        except ValidationError as error:
            raise forms.ValidationError(error.messages) from None


@administrator
@require_http_methods(["GET", "POST"])
def moderation_support_us(request):
    from .profiles import public_profile
    current = support_url()
    action = request.POST.get("action") if request.method == "POST" else None
    form = SupportLinkForm(request.POST if action == "link" else None, initial={"url": current})
    status = 200
    if request.method == "POST":
        if action == "link":
            if form.is_valid():
                saved = save_support_url(request.user, form.cleaned_data["url"])
                messages.success(request, gettext('Lenken er lagret. «Støtt oss» vises nå i menyen.') if saved
                                 else gettext('Lenken er fjernet. «Støtt oss» er skjult i menyen.'))
                return redirect("moderation_support_us")
            status = 400
        elif action in {"thank", "unthank"}:
            try:
                user_id = int(request.POST.get("user_id", ""))
            except ValueError:
                return HttpResponseBadRequest(gettext('Ukjent bruker.'))
            target = get_object_or_404(get_user_model(), pk=user_id)
            try:
                if action == "thank":
                    thank(request.user, target, note=request.POST.get("note", "")[:200])
                    messages.success(request, gettext('%(name)s har fått merket og rammen. Brukeren velger selv på kontosiden om de skal vises.') % {"name": target.username})
                else:
                    unthank(request.user, target)
                    messages.success(request, gettext('Merket og rammen er fjernet fra %(name)s.') % {"name": target.username})
            except CosmeticError as error:
                messages.error(request, str(error))
            back = request.POST.get("q", "").strip()[:80]
            return redirect(f"{request.path}?{urlencode({'q': back})}" if back else request.path)
        else:
            return HttpResponseBadRequest(gettext('Ukjent handling.'))
    query = request.GET.get("q", "").strip()[:80]
    found = []
    thanked = supporters()
    thanked_ids = {entry["user"].pk for entry in thanked}
    if len(query) >= 2:
        users = (get_user_model().objects.filter(is_active=True)
                 .filter(Q(username__icontains=query) | Q(public_profile__display_name__icontains=query))
                 .select_related("public_profile").order_by("username")[:20])
        found = [{"user": user, "profile": public_profile(user), "supporter": user.pk in thanked_ids} for user in users]
    return render(request, "home/moderation_support_us.html", {
        "form": form, "current_url": current, "q": query, "found": found, "supporters": thanked}, status=status)
