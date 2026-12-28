from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class HomeConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'home'
    verbose_name = gettext_lazy("Nettsted")

    def ready(self):
        from . import i18n_checks  # noqa: F401
        # Notifications are written in the language of the person's last login.
        from django.contrib.auth.signals import user_logged_in

        def remember_language(sender, request, user, **kwargs):
            from .notifications import remember_language as remember
            remember(user, getattr(request, "LANGUAGE_CODE", "nb"))

        user_logged_in.connect(remember_language, weak=False, dispatch_uid="home.notifications.language")
        # Thanks to the first users: an account made in 2026 gets the pioneer frame (home/early_thanks.py).
        from django.conf import settings
        from django.db.models.signals import post_save
        from .early_thanks import account_created
        post_save.connect(account_created, sender=settings.AUTH_USER_MODEL, weak=False,
                          dispatch_uid="home.early_thanks.pioneer")
