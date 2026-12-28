"""Prevent a deployment silently mixing untranslated UI with Django English."""
from pathlib import Path

from django.conf import settings
from django.core.checks import Error, register


@register('translation')
def check_project_catalogues(app_configs, **kwargs):
    if not settings.USE_I18N:
        return []
    missing = [str(Path(language) / 'LC_MESSAGES' / (domain + '.mo'))
        for language in ('nb', 'en_GB') for domain in ('django', 'djangojs')
        if not (Path(settings.BASE_DIR) / 'locale' / language / 'LC_MESSAGES' / (domain + '.mo')).is_file()]
    if missing:
        return [Error('Compiled EnvoyAtlas translations are missing: ' + ', '.join(missing),
            hint='Install requirements-dev.txt, then run: python manage.py build_translations',
            id='home.E001')]
    return []
