"""Cosmetics pages: choosing on the account page, giving in the moderation tools."""
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_GET, require_http_methods, require_POST, require_safe

from .cosmetic_art import ArtError
from .cosmetic_uploads import create as create_art, delete_draft, publish, replace as replace_art, update_texts
from .cosmetics import (CENTRE, FRAME, KIND_LABELS, KINDS, PATTERN, PATTERN_TONES, SOURCE_LABELS, TAG, TAG_STYLES, UNIT, CosmeticError,
                        art_item, equip, grant, item, items, owned, preview_centre, preview_pattern, preview_units, revoke)
from .cosmetics_models import CosmeticArt, CosmeticArtImage, UserCosmetic
from .moderation_views import administrator

# Sample country colours for the previews of uploaded patterns, troops and supply centre markers: light, dark and in between.
SAMPLE_COLOURS = ("#d64541", "#3f7cc4", "#e8c547", "#4a9b5a", "#8a5ab8", "#f2f2f2", "#3b3b3b", "#e07b39")


def _entry(entry):
    return {"key": entry.key, "kind": entry.kind, "kind_label": KIND_LABELS[entry.kind], "name": entry.name,
            "label": entry.label, "art": dict(entry.art), "style": entry.style, "uploaded": entry.uploaded,
            "pattern": preview_pattern(entry.key, entry=entry) if entry.kind == PATTERN else None,
            "units": preview_units(entry.key, entry=entry) if entry.kind == UNIT else None,
            "centre": preview_centre(entry.key, entry=entry) if entry.kind == CENTRE else None}


@require_safe
def cosmetic_art_image(request, digest):
    """A picture of uploaded art. Published pictures never change (a new file gets a new address)."""
    rows = list(CosmeticArtImage.objects.filter(digest=digest).exclude(part="source").select_related("art")
                .only("data", "art__status")[:5])
    public = any(row.art.status == CosmeticArt.PUBLISHED for row in rows)
    if not rows or not (public or (request.user.is_authenticated and request.user.is_active and request.user.is_superuser)):
        raise Http404
    response = HttpResponse(bytes(rows[0].data), content_type="image/png")
    response["Cache-Control"] = "public, max-age=31536000, immutable" if public else "private, no-store"
    response["Content-Disposition"] = 'inline; filename="art.png"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


def account_context(user):
    """The account page: the user's items per kind and what is chosen now."""
    from .social_models import Profile
    profile = Profile.objects.filter(user=user).first()
    mine = owned(user)
    groups = []
    for kind in KINDS:
        if mine[kind]:
            # "None" is checked when the shown key is no longer in the collection.
            current = getattr(profile, kind, "") if profile else ""
            groups.append({"kind": kind, "label": KIND_LABELS[kind],
                           "current": current if any(entry.key == current for entry in mine[kind]) else "",
                           "items": [_entry(entry) for entry in mine[kind]]})
    from .support_us import SUPPORTER_ITEMS
    supporter = any(entry.key in SUPPORTER_ITEMS for kind in KINDS for entry in mine[kind])
    return {"groups": groups, "supporter": supporter}


@login_required
@require_POST
def account_cosmetics(request):
    # Only the kinds on the form change; a kind without items is not shown there.
    try:
        equip(request.user, {kind: request.POST.get(kind, "") for kind in KINDS if kind in request.POST})
    except CosmeticError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, gettext('Valget er lagret.'))
    return redirect(reverse("account") + "#cosmetics")


class GrantForm(forms.Form):
    key = forms.ChoiceField(label=gettext_lazy('Kosmetikk'))
    note = forms.CharField(label=gettext_lazy('Notat (valgfritt, bare synlig for administratorer)'), max_length=200, required=False)

    def __init__(self, *args, available, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["key"].choices = [(KIND_LABELS[kind], [(entry.key, entry.name) for entry in available if entry.kind == kind])
                                      for kind in KINDS if any(entry.kind == kind for entry in available)]


@administrator
@require_GET
def moderation_cosmetics(request):
    from .profiles import public_profile
    query = request.GET.get("q", "").strip()[:80]
    found = []
    if len(query) >= 2:
        users = (get_user_model().objects.filter(is_active=True)
                 .filter(Q(username__icontains=query) | Q(public_profile__display_name__icontains=query))
                 .select_related("public_profile").order_by("username")[:20])
        found = [{"user": user, "profile": public_profile(user)} for user in users]
    counts = dict(UserCosmetic.objects.order_by().values_list("key").annotate(total=Count("id")))
    latest = UserCosmetic.objects.select_related("user", "granted_by").order_by("-granted_at", "-id")[:30]
    return render(request, "home/moderation_cosmetics.html", {
        "q": query, "found": found,
        "catalogue": [{**_entry(entry), "owners": counts.get(entry.key, 0)} for entry in items()],
        "latest": [{"row": row, "item": item(row.key)} for row in latest]})


@administrator
@require_http_methods(["GET", "POST"])
def moderation_user_cosmetics(request, user_id):
    from .social_models import Profile
    target = get_object_or_404(get_user_model(), pk=user_id)
    rows = list(UserCosmetic.objects.filter(user=target).select_related("granted_by"))
    available = [entry for entry in items() if entry.key not in {row.key for row in rows}]
    action = request.POST.get("action") if request.method == "POST" else None
    form = GrantForm(request.POST if action == "grant" else None, available=available)
    status = 200
    if request.method == "POST":
        if action not in {"grant", "revoke"}:
            return HttpResponseBadRequest(gettext('Ukjent handling.'))
        try:
            if action == "grant" and form.is_valid():
                grant(request.user, target, form.cleaned_data["key"], note=form.cleaned_data["note"])
                messages.success(request, gettext('Kosmetikken er gitt. Brukeren velger selv på kontosiden om den skal vises.'))
                return redirect("moderation_user_cosmetics", user_id=target.pk)
            if action == "revoke":
                revoke(request.user, target, request.POST.get("key", ""))
                messages.success(request, gettext('Kosmetikken er fjernet fra brukeren.'))
                return redirect("moderation_user_cosmetics", user_id=target.pk)
        except CosmeticError as error:
            if action == "grant":
                form.add_error(None, str(error))
            else:
                messages.error(request, str(error))
        status = 400
    profile = Profile.objects.filter(user=target).first()
    showing = [{"kind": KIND_LABELS[kind], "item": item(getattr(profile, kind, "") if profile else "", kind)} for kind in KINDS]
    return render(request, "home/moderation_user_cosmetics.html", {
        "target_user": target, "form": form, "available": available, "showing": showing,
        "rows": [{"row": row, "item": item(row.key), "source": SOURCE_LABELS.get(row.source, row.source)} for row in rows]},
        status=status)


class ArtTextsForm(forms.Form):
    name_nb = forms.CharField(label=gettext_lazy('Navn på norsk'), max_length=80)
    name_en = forms.CharField(label=gettext_lazy('Navn på engelsk'), max_length=80)
    label_nb = forms.CharField(label=gettext_lazy('Tekst i merket på norsk (bare merker)'), max_length=40, required=False)
    label_en = forms.CharField(label=gettext_lazy('Tekst i merket på engelsk (bare merker)'), max_length=40, required=False)
    tag_style = forms.ChoiceField(label=gettext_lazy('Farge på merket (bare merker)'), choices=list(TAG_STYLES.items()),
                                  required=False, initial="blue")
    pattern_tone = forms.ChoiceField(label=gettext_lazy('Fargetone for mønsteret (bare landmønstre)'), choices=list(PATTERN_TONES.items()),
                                     required=False, initial="auto")

    def texts(self, kind):
        data = self.cleaned_data
        return {"name_nb": data["name_nb"], "name_en": data["name_en"], "label_nb": data.get("label_nb", ""),
                "label_en": data.get("label_en", ""), "style": data.get("tag_style") if kind == TAG else data.get("pattern_tone", "")}


class ArtFileForm(forms.Form):
    file = forms.FileField(label=gettext_lazy('Fil fra malen (.ora)'),
                           help_text=gettext_lazy('Lagret i Krita som OpenRaster (.ora) fra en av tegnemalene. Høyst 20 MB.'))


class ArtUploadForm(ArtTextsForm, ArtFileForm):
    kind = forms.ChoiceField(label=gettext_lazy('Type'), choices=[(kind, KIND_LABELS[kind]) for kind in KINDS])
    field_order = ["kind", "file", "name_nb", "name_en", "label_nb", "label_en", "tag_style", "pattern_tone"]


def _texts_form(art, data=None):
    initial = {"name_nb": art.name_nb, "name_en": art.name_en, "label_nb": art.label_nb, "label_en": art.label_en,
               "tag_style": art.style or "blue", "pattern_tone": art.style or "auto"}
    form = ArtTextsForm(data, initial=initial, prefix="texts")
    # Only the fields this kind uses.
    if art.kind != TAG:
        for name in ("label_nb", "label_en", "tag_style"):
            del form.fields[name]
    if art.kind != PATTERN:
        del form.fields["pattern_tone"]
    return form


def _previews(art):
    entry = art_item(art)
    if art.kind == FRAME:
        return {"frame": entry.url("frame"), "sizes": (30, 48, 64, 128)}
    if art.kind == TAG:
        return {"icon": entry.url("icon"), "style": entry.style, "key": entry.key, "labels": (art.label_nb, art.label_en)}
    if art.kind == PATTERN:
        return {"patterns": [preview_pattern(None, colour, entry, px=120) for colour in SAMPLE_COLOURS]}
    if art.kind == CENTRE:
        return {"centres": [{"colour": colour, "sizes": [preview_centre(None, colour, entry, px=size) for size in (10, 16, 24)]}
                            for colour in SAMPLE_COLOURS]}
    return {"units": [{"colour": colour, "sizes": [preview_units(None, colour, entry, px=size * 2) for size in (16, 24, 40)]}
                      for colour in SAMPLE_COLOURS]}


@administrator
@require_http_methods(["GET", "POST"])
def moderation_cosmetic_art(request):
    """Uploaded art: the list and the upload form."""
    form = ArtUploadForm(request.POST or None, request.FILES or None)
    status = 200
    if request.method == "POST":
        if form.is_valid():
            kind = form.cleaned_data["kind"]
            try:
                art = create_art(request.user, kind, form.cleaned_data["file"], **form.texts(kind))
            except (ArtError, CosmeticError) as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, gettext('Filen er lest. Se over forhåndsvisningen, og publiser når den er klar.'))
                return redirect("moderation_cosmetic_art_detail", art_id=art.pk)
        status = 400
    counts = dict(UserCosmetic.objects.order_by().values_list("key").annotate(total=Count("id")))
    arts = [{"art": art, "kind_label": KIND_LABELS.get(art.kind, art.kind), "owners": counts.get(art.key, 0),
             "entry": _entry(art_item(art))} for art in CosmeticArt.objects.order_by("-created_at", "-pk")]
    return render(request, "home/moderation_cosmetic_art.html", {"form": form, "arts": arts}, status=status)


@administrator
@require_http_methods(["GET", "POST"])
def moderation_cosmetic_art_detail(request, art_id):
    art = get_object_or_404(CosmeticArt, pk=art_id)
    action = request.POST.get("action") if request.method == "POST" else None
    texts_form = _texts_form(art, request.POST if action == "texts" else None)
    file_form = ArtFileForm(request.POST if action == "replace" else None, request.FILES if action == "replace" else None)
    status = 200
    if request.method == "POST":
        if action not in {"publish", "delete", "texts", "replace"}:
            return HttpResponseBadRequest(gettext('Ukjent handling.'))
        try:
            if action == "publish":
                publish(request.user, art)
                messages.success(request, gettext('Gjenstanden er publisert. Nå kan den deles ut under «Gi kosmetikk».'))
                return redirect("moderation_cosmetic_art_detail", art_id=art.pk)
            if action == "delete":
                delete_draft(request.user, art)
                messages.success(request, gettext('Utkastet er slettet.'))
                return redirect("moderation_cosmetic_art")
            if action == "texts" and texts_form.is_valid():
                update_texts(request.user, art, **texts_form.texts(art.kind))
                messages.success(request, gettext('Navnene er lagret.'))
                return redirect("moderation_cosmetic_art_detail", art_id=art.pk)
            if action == "replace" and file_form.is_valid():
                replace_art(request.user, art, file_form.cleaned_data["file"])
                messages.success(request, gettext('Den nye filen er lest. Se over forhåndsvisningen.'))
                return redirect("moderation_cosmetic_art_detail", art_id=art.pk)
        except (ArtError, CosmeticError) as error:
            target = {"texts": texts_form, "replace": file_form}.get(action)
            if target is not None:
                target.add_error(None, str(error))
            else:
                messages.error(request, str(error))
        status = 400
    return render(request, "home/moderation_cosmetic_art_detail.html", {
        "art": art, "kind_label": KIND_LABELS.get(art.kind, art.kind), "texts_form": texts_form, "file_form": file_form,
        "preview": _previews(art), "owners": UserCosmetic.objects.filter(key=art.key).count(),
        "published": art.status == CosmeticArt.PUBLISHED}, status=status)
