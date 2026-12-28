"""Use Django's standard persistent language cookie and JavaScript catalogue."""
from django.http import HttpResponseBadRequest
from django.utils.translation import gettext
from django.views.decorators.http import require_POST
from django.views.i18n import set_language


@require_POST
def choose_language(request):
    if request.POST.get('language') not in {'nb', 'en-gb'}:
        return HttpResponseBadRequest(gettext('Velg Norsk eller English.'))
    return set_language(request)
