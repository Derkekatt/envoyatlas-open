from .site_email import email_configuration
from django.conf import settings


def dark_mode_for(user):
    """True when a signed-in user has chosen dark mode on the account page."""
    if not getattr(user, "is_authenticated", False):
        return False
    from .social_models import Profile
    try:
        return bool(user.public_profile.dark_mode)
    except Profile.DoesNotExist:
        return False


def site_context(request):
    from .email_factor import local_admin_bypass

    config = email_configuration()
    # A request stopped before the login was read (for example a bad host,
    # which gives the 400 page) has no user yet: treat it as a visitor.
    user = getattr(request, "user", None)
    if user is None:
        from django.contrib.auth.models import AnonymousUser
        user = AnonymousUser()
    moderator = user.is_authenticated and user.is_active and user.is_staff and (
        user.is_superuser or user.has_perm("home.review_report") or user.has_perm("home.handle_support"))
    dark_mode = dark_mode_for(user)
    from .google_login import google_login_available
    from .support_us import support_url
    from .community_links import community_links
    from .script_texts import script_texts_url
    return {"site_name": config.site_name, "can_moderate_site": moderator,
            "site_beta": settings.SITE_BETA,
            "desktop_workshop": getattr(settings, "DESKTOP_WORKSHOP", False),
            "local_admin_2fa_bypass": hasattr(request, "user") and local_admin_bypass(request),
            "site_theme": "dark" if dark_mode else "light",
            "script_texts_url": script_texts_url(),
            "google_login_available": google_login_available(),
            # «Støtt oss» in the menu only when an administrator has saved the link.
            "support_us_url": support_url(config),
            # Discord, YouTube, TikTok, X and Reddit at the foot of the page (15 December 2026).
            "community_links": community_links(config),
            **share_context(request)}


def share_context(request):
    """What search engines and link previews read (15 December 2026).

    One description and one picture for the whole site. The canonical address
    is given only for the public pages in sitemap.xml, always on the
    configured origin, never the request's Host header.
    """
    from django.templatetags.static import static
    from django.utils.translation import get_language, gettext
    from .trust_views import public_paths, site_origin
    origin = site_origin()
    path = getattr(request, "path", "") or "/"
    image = static("home/share-1200x630.jpg")
    canonical = origin + path if path in public_paths() else ""
    return {"share_description": gettext('Gratis strategispill i nettleseren om forhandling og svik, i stil med brettspillet Diplomacy. '
                                         'Spill med venner eller nye motspillere, på klassiske kart eller dine egne.'),
            "share_title": gettext('Diplomacy med venner og nye motspillere') + " · EnvoyAtlas",
            "share_image": image if image.startswith(("http://", "https://")) else origin + image,
            "share_url": canonical or origin + path,
            "share_locale": "nb_NO" if (get_language() or "").startswith("nb") else "en_GB",
            "canonical_url": canonical}
