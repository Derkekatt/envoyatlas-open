"""Country preference without external requests; Django handles translation."""
from functools import lru_cache
from ipaddress import ip_address, ip_network
from pathlib import Path
import re

from django.conf import settings
from django.utils.cache import patch_cache_control, patch_vary_headers
from django.utils.deprecation import MiddlewareMixin
from django.utils import translation
from django.utils.translation.trans_real import parse_accept_lang_header


def preferred_browser_language(header):
    for language, quality in parse_accept_lang_header(header or ''):
        if not quality:
            continue
        root = language.lower().split('-')[0]
        if root in {'nb', 'no', 'nn'}:
            return 'nb'
        if root == 'en':
            return 'en-gb'
    return 'en-gb'


def _country_code(value):
    value = str(value or '').upper()
    return value if re.fullmatch('[A-Z]{2}', value) and value not in {'XX', 'ZZ'} else None


@lru_cache(maxsize=1)
def _geoip_reader(database_path):
    # A local database is optional. Neither an IP nor a language is sent to a
    # third-party API. Recreate the reader after replacing its database file.
    from geoip2.database import Reader
    return Reader(database_path)


def request_country(request):
    try:
        peer = ip_address(request.META.get('REMOTE_ADDR', ''))
    except ValueError:
        return None
    trusted = getattr(settings, 'LANGUAGE_COUNTRY_TRUSTED_PROXIES', ())
    for network in trusted:
        try:
            is_trusted = peer in ip_network(network, strict=False)
        except ValueError:
            continue
        if is_trusted:
            # Only accept a configured header from a configured trusted peer.
            # That proxy must remove/replace the visitor's original header.
            header = getattr(settings, 'LANGUAGE_COUNTRY_HEADER', 'HTTP_CF_IPCOUNTRY')
            country = _country_code(request.META.get(header))
            if country:
                return country
    database_path = getattr(settings, 'LANGUAGE_GEOIP_DATABASE', '')
    if not database_path or not peer.is_global or not Path(database_path).is_file():
        return None
    try:
        return _country_code(_geoip_reader(str(database_path)).country(str(peer)).country.iso_code)
    except (ImportError, OSError, ValueError, LookupError):
        return None
    except Exception:
        # Missing/corrupt/unsupported databases must not break login or gameplay.
        return None


class AutomaticLanguageMiddleware(MiddlewareMixin):
    """Supply Django LocaleMiddleware's fallback, without replacing its cookie."""
    def process_request(self, request):
        request.previous_language = translation.get_language()
        request.original_accept_language = request.META.get('HTTP_ACCEPT_LANGUAGE', '')
        manual = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
        if manual in {'nb', 'en-gb'}:
            request.language_selection_source = 'manual'
            request.META['HTTP_ACCEPT_LANGUAGE'] = manual
            return
        # Discard invalid/unsupported cookies rather than letting them outrank
        # the explicitly supported two languages inside LocaleMiddleware.
        request.COOKIES.pop(settings.LANGUAGE_COOKIE_NAME, None)
        country = request_country(request)
        if country:
            selected = 'nb' if country == 'NO' else 'en-gb'
            request.language_selection_source = 'country'
        else:
            selected = preferred_browser_language(request.original_accept_language)
            request.language_selection_source = 'browser'
        request.META['HTTP_ACCEPT_LANGUAGE'] = selected

    def process_response(self, request, response):
        patch_vary_headers(response, ('Cookie', 'Accept-Language'))
        if getattr(request, 'language_selection_source', '') == 'country':
            patch_cache_control(response, private=True)
        header = getattr(settings, 'LANGUAGE_COUNTRY_HEADER', 'HTTP_CF_IPCOUNTRY')
        if getattr(settings, 'LANGUAGE_COUNTRY_TRUSTED_PROXIES', ()) and header.startswith('HTTP_'):
            patch_vary_headers(response, (header[5:].replace('_', '-'),))
        # Keep fixed text and JSON errors in the selected language; source
        # values, names, chat and map content have never passed through here.
        previous = getattr(request, 'previous_language', None)
        if previous is None:
            translation.deactivate_all()
        else:
            translation.activate(previous)
        return response
