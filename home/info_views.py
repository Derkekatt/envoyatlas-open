"""Public help, voluntary support information and administrator-owned videos."""
from django.utils.translation import gettext, gettext_lazy
from functools import wraps

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from .info_models import HelpVideo, VIDEO_CATEGORIES
from .info_video_service import (MAX_VIDEO_BYTES, stream_video, validate_video_upload,
                                 validate_video_url, validate_youtube_url, video_administrator,
                                 video_presentation)


def administrator_required(view):
    @login_required
    @never_cache
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not video_administrator(request.user):
            raise PermissionDenied
        response = view(request, *args, **kwargs)
        response["X-Robots-Tag"] = 'noindex, nofollow'
        return response
    return wrapped


@require_GET
def info_home(request):
    return render(request, "home/info_home.html")


@require_GET
def info_reporting(request):
    return render(request, "home/info_reporting.html")


@require_GET
def info_guide(request):
    return render(request, "home/info_guide.html")


def _picture_language(request):
    return "en" if str(getattr(request, "LANGUAGE_CODE", "nb")).startswith("en") else "nb"


def _picture_theme(request):
    """The guide pictures exist in light and dark mode (9 December 2026):
    "" for light, "-dark" for dark, as the page itself is shown."""
    from .site_context import dark_mode_for
    return "-dark" if dark_mode_for(request.user) else ""


def _picture_variant(request):
    return _picture_language(request) + _picture_theme(request)


@require_GET
def info_getting_started(request):
    from .guide_content import GETTING_STARTED
    return render(request, "home/info_getting_started.html", {"steps": GETTING_STARTED, "picture_variant": _picture_variant(request)})


@require_GET
def info_situations(request):
    from .guide_content import SITUATION_GROUPS, SITUATIONS
    groups = [(label, [item for item in SITUATIONS if item["group"] == key]) for key, label in SITUATION_GROUPS]
    return render(request, "home/info_situations.html", {"groups": groups, "picture_theme": _picture_theme(request)})


@require_GET
def info_situation(request, slug):
    from django.http import Http404
    from .guide_content import STAGES, neighbours, situation
    item = situation(slug)
    if item is None:
        raise Http404
    previous, following = neighbours(slug)
    theme = _picture_theme(request)
    pictures = [{"stage": STAGES[stage], "caption": caption, "file": f"home/guide/situation-{slug}-{stage}{theme}.webp"}
                for stage, caption in item["captions"].items()]
    return render(request, "home/info_situation.html", {"item": item, "pictures": pictures,
                                                         "previous": previous, "following": following})


@require_GET
def info_workshop_guide(request):
    from .guide_content import WORKSHOP
    return render(request, "home/info_workshop_guide.html", {"steps": WORKSHOP, "picture_variant": _picture_variant(request)})


@require_GET
def info_workshop_tools(request):
    """«Kartverktøy» (21 Dec 2026): every map workshop tool and special situation, one card each."""
    from .workshop_tools import grouped
    return render(request, "home/info_workshop_tools.html", {"groups": grouped()})


@require_GET
def info_workshop_tool(request, slug):
    """One tool or situation, with the whole list beside it so the next one is one click away."""
    from .guide_content import WORKSHOP
    from .workshop_tools import GROUPS, grouped, neighbours, tool
    item = tool(slug)
    if item is None:
        raise Http404
    previous, following = neighbours(slug)
    picture = None
    step = next((step for step in WORKSHOP if item["picture"] and step["picture"] == item["picture"]), None)
    if step:
        picture = {"file": f"home/guide/{step['picture']}-{_picture_variant(request)}.webp",
                   "width": step["width"], "height": step["height"], "caption": step["caption"], "step": step["title"]}
    return render(request, "home/info_workshop_tool.html", {
        "item": item, "group_label": dict(GROUPS)[item["group"]], "situation": item["group"] == "situations",
        "related": [tool(other) for other in item["related"]], "picture": picture, "groups": grouped(),
        "previous": previous, "following": following})


@require_GET
def info_videos(request):
    category = request.GET.get("category", "")
    rows = HelpVideo.objects.filter(published=True)
    if category in dict(VIDEO_CATEGORIES):
        rows = rows.filter(category=category)
    else:
        category = ""
    videos = [video_presentation(video) for video in rows]
    return render(request, "home/info_videos.html", {"videos": videos, "categories": VIDEO_CATEGORIES,
        "selected_category": category, "may_manage_videos": video_administrator(request.user)})


@require_safe
def info_video_file(request, video_id):
    rows = HelpVideo.objects.all()
    if not video_administrator(request.user):
        rows = rows.filter(published=True)
    video = get_object_or_404(rows, pk=video_id)
    return stream_video(request, video)


class HelpVideoForm(forms.Form):
    title = forms.CharField(label=gettext_lazy('Tittel (valgfritt for YouTube)'), max_length=160, required=False,
                            help_text=gettext_lazy('Uten tittel vises «YouTube». Du kan legge til din egen tittel senere.'))
    description = forms.CharField(label=gettext_lazy('Beskrivelse'), max_length=3000, required=False,
                                  widget=forms.Textarea(attrs={"rows": 4}))
    category = forms.ChoiceField(label=gettext_lazy('Kategori'), choices=VIDEO_CATEGORIES, required=False,
                                 initial="getting_started")
    display_order = forms.IntegerField(label=gettext_lazy('Visningsrekkefølge'), min_value=0, max_value=1000000,
                                      initial=0, required=False, help_text=gettext_lazy('Lavest tall vises først. Lik rekkefølge sorteres etter tittel.'))
    published = forms.BooleanField(label=gettext_lazy('Publisert – synlig for alle'), required=False)
    source = forms.ChoiceField(label=gettext_lazy('Videokilde'), required=False, initial="youtube",
        choices=[("youtube", gettext_lazy('YouTube (anbefalt)')), ("link", gettext_lazy('Annen videolenke')),
                 ("upload", gettext_lazy('Opplastet MP4/WebM'))])
    external_url = forms.CharField(label=gettext_lazy('Videolenke'), max_length=1000, required=False,
        widget=forms.URLInput(attrs={"placeholder": "https://www.youtube.com/watch?v=…"}),
        help_text=gettext_lazy('Lim inn YouTube-lenken. Ingen HTML eller innbyggingskode er nødvendig.'))
    upload = forms.FileField(label=gettext_lazy('Videofil'), required=False,
        widget=forms.FileInput(attrs={"accept": "video/mp4,video/webm,.mp4,.webm"}),
        help_text=gettext_lazy('MP4 eller WebM, høyst 50 MiB. Ved redigering beholdes eksisterende fil hvis du ikke velger en ny.'))

    def __init__(self, *args, video=None, **kwargs):
        self.video = video
        super().__init__(*args, **kwargs)

    def clean(self):
        data = super().clean()
        source, url, upload = data.get("source") or "youtube", data.get("external_url", ""), data.get("upload")
        data["source"] = source
        data["category"] = data.get("category") or "getting_started"
        data["display_order"] = data.get("display_order") or 0
        if not data.get("title"):
            if source == "youtube":
                data["title"] = "YouTube"
            else:
                self.add_error("title", gettext('Skriv inn en tittel.'))
        if source in {"youtube", "link"}:
            if upload:
                self.add_error("upload", gettext('Velg enten lenke eller fil, ikke begge samtidig.'))
            if not url:
                self.add_error("external_url", gettext('Skriv inn en videolenke.'))
            else:
                try:
                    data["external_url"] = validate_youtube_url(url) if source == "youtube" else validate_video_url(url)
                except ValidationError as error:
                    self.add_error("external_url", error)
        elif source == "upload":
            if url:
                self.add_error("external_url", gettext('Tøm videolenken når du bruker en opplastet fil.'))
            if upload:
                try:
                    data["upload_mime"] = validate_video_upload(upload)
                except ValidationError as error:
                    self.add_error("upload", error)
            elif not (self.video and self.video.file):
                self.add_error("upload", gettext('Velg en MP4- eller WebM-fil.'))
        return data


def _remove_file(storage, name):
    # Never let a storage outage turn a completed database transaction into a
    # misleading HTTP failure. An unused file can be cleaned up later.
    try:
        storage.delete(name)
    except OSError:
        import logging
        logging.getLogger(__name__).warning(gettext('Unused instruction video file could not be removed.'))


def _save_video(form, video):
    data, new_name = form.cleaned_data, ""
    old_name = video.file.name if video.file else ""
    storage = video.file.storage
    try:
        with transaction.atomic():
            for field in ("title", "description", "category", "display_order", "published"):
                setattr(video, field, data[field])
            if data["source"] in {"youtube", "link"}:
                video.external_url = data["external_url"]
                video.file, video.file_mime, video.file_size = "", "", 0
            else:
                video.external_url = ""
                upload = data.get("upload")
                if upload:
                    video.file.save(upload.name, upload, save=False)
                    new_name = video.file.name
                    video.file_mime, video.file_size = data["upload_mime"], upload.size
            video.save()
            if old_name and old_name != video.file.name:
                transaction.on_commit(lambda: _remove_file(storage, old_name))
    except Exception:
        if new_name:
            _remove_file(storage, new_name)
        raise
    return video


@administrator_required
@require_GET
def info_videos_manage(request):
    return render(request, "home/info_videos_manage.html", {"videos": HelpVideo.objects.all()})


@administrator_required
@require_http_methods(["GET", "POST"])
def info_video_edit(request, video_id=None):
    video = get_object_or_404(HelpVideo, pk=video_id) if video_id else HelpVideo()
    initial = {field: getattr(video, field) for field in
               ("title", "description", "category", "display_order", "published", "external_url")}
    existing_preview = video_presentation(video)
    initial["source"] = "upload" if video.file else ("link" if video.external_url and not video.youtube_id else "youtube")
    form = HelpVideoForm(request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None, initial=initial, video=video)
    status, preview = 200, existing_preview if video_id and video.youtube_id else None
    if request.method == "POST":
        if form.is_valid():
            action = request.POST.get("action", "save")
            if action == "preview":
                if form.cleaned_data["source"] == "youtube":
                    preview = video_presentation(HelpVideo(title=form.cleaned_data["title"],
                        external_url=form.cleaned_data["external_url"]))
                else:
                    form.add_error(None, gettext('Forhåndsvis en YouTube-lenke her. Andre videoer kan lagres som utkast først.'))
                    status = 400
                return render(request, "home/info_video_edit.html", {"form": form, "video": video,
                    "editing": bool(video_id), "preview": preview, "max_video_mib": MAX_VIDEO_BYTES // (1024 * 1024)}, status=status)
            if action in {"publish", "draft"}:
                form.cleaned_data["published"] = action == "publish"
            try:
                _save_video(form, video)
            except (OperationalError, IntegrityError):
                form.add_error(None, gettext('Videoen ble ikke lagret. Databasen er opptatt; last siden på nytt og prøv igjen.'))
                status = 409
            except OSError:
                form.add_error(None, gettext('Videofilen kunne ikke lagres. Kontroller ledig lagringsplass og prøv igjen.'))
                status = 409
            else:
                messages.success(request, gettext('Videoen er publisert.') if video.published else gettext('Videoutkastet er lagret og er bare synlig for administrator.'))
                return redirect("info_videos_manage")
        else:
            status = 400
    return render(request, "home/info_video_edit.html", {"form": form, "video": video, "editing": bool(video_id),
        "preview": preview, "max_video_mib": MAX_VIDEO_BYTES // (1024 * 1024)}, status=status)


@administrator_required
@require_http_methods(["GET", "POST"])
def info_video_delete(request, video_id):
    video = get_object_or_404(HelpVideo, pk=video_id)
    if request.method == "POST":
        if request.POST.get("confirm") != str(video.pk):
            return render(request, "home/info_video_delete.html", {"video": video,
                "error": gettext('Bekreft slettingen med knappen nedenfor.')}, status=400)
        storage, name = video.file.storage, video.file.name
        try:
            with transaction.atomic():
                video.delete()
                if name:
                    transaction.on_commit(lambda: _remove_file(storage, name))
        except (OperationalError, IntegrityError):
            return render(request, "home/info_video_delete.html", {"video": video,
                "error": gettext('Videoen kunne ikke slettes nå. Last siden på nytt og prøv igjen.')}, status=409)
        messages.success(request, gettext('Videoen er slettet fra oversikten.'))
        return redirect("info_videos_manage")
    return render(request, "home/info_video_delete.html", {"video": video})


@require_GET
def info_donate(request):
    # A configuration hook is present, but enabling it never invents a payment
    # processor, collects card details or declares a donation received.
    # «Støtt oss» (12 December 2026): with a saved link the page sends the
    # visitor to Buy Me a Coffee. Paying happens there, never here.
    from .cosmetics import item
    from .support_us import SUPPORTER_ITEMS, is_supporter, support_url
    return render(request, "home/info_donate.html", {
        "payments_requested": bool(getattr(settings, "SUPPORT_PAYMENTS_ENABLED", False)),
        "may_preview_thanks": video_administrator(request.user),
        "coffee_url": support_url(), "is_supporter": is_supporter(request.user),
        "may_set_link": bool(request.user.is_authenticated and request.user.is_active and request.user.is_superuser),
        "thanks_items": [item(key) for key in SUPPORTER_ITEMS]})


@administrator_required
@require_GET
def info_thanks_preview(request):
    return render(request, "home/info_thanks_preview.html")
