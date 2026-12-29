"""The texts the scripts show, as one file for each language (28 December 2026).

Nearly every page waits for this file before it shows anything. It used to be
made again and sent whole each time, 106 kB for every page opened. Now its
address says which language and which texts it has, so the browser keeps it
until a release changes a text, and the first time it comes compressed.
"""
from functools import lru_cache
import hashlib

from django.http import HttpResponse, HttpResponseNotModified
from django.urls import reverse
from django.utils import translation
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET
from django.views.i18n import JavaScriptCatalog

from .compression import ACCEPTS, pack
from .stored_layout import current_language, site_languages


@lru_cache(maxsize=None)
def _file(language):
    """(name, the file, the file compressed). The texts only change with a release."""
    with translation.override(language):
        body = JavaScriptCatalog().get(None).content
    return f"{language}-{hashlib.blake2b(body, digest_size=8).hexdigest()}", body, pack(body)


def script_texts_url():
    return f"{reverse('javascript-catalog')}?v={_file(current_language())[0]}"


@require_GET
def script_texts(request):
    wanted = request.GET.get("v", "")
    language = wanted.rpartition("-")[0]
    name, body, packed = _file(language if language in site_languages() else current_language())
    if f'"{name}"' in request.headers.get("If-None-Match", ""):
        response = HttpResponseNotModified()
    elif ACCEPTS.search(request.headers.get("Accept-Encoding", "")):
        response = HttpResponse(packed, headers={"Content-Encoding": "gzip"})
    else:
        response = HttpResponse(body)
    response["Content-Type"] = 'text/javascript; charset="utf-8"'
    response["Content-Language"] = name.rpartition("-")[0]
    response["ETag"] = f'"{name}"'
    response["Cache-Control"] = "private, max-age=31536000, immutable" if wanted == name else "private, no-cache"
    patch_vary_headers(response, ("Accept-Encoding",))
    return response
