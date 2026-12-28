"""Simple numbers for the administrator (16 December 2026).

Everything here is a sum. The page uses data the site already keeps (when an
account was made, the last login, «Vis når jeg nylig har vært aktiv» and the
parties) and one new counter: how many pages were opened each day, and how
many of them by someone who was logged in. No IP address, cookie, page address
or user is stored with the counter, so the privacy policy stays true.
"""
from datetime import datetime, time, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from .site_stats_models import DailyPageViews

KEEP_DAYS = 400
TABLE_DAYS = 30
# Pages the administrators use themselves, and machine requests.
SKIPPED_PREFIXES = ("/admin/", "/moderation/", "/static/", "/media/", "/healthz/", "/cosmetic-art/")
# Read for this one request to leave out search engines and link previews.
# It is never stored.
ROBOT_WORDS = ("bot", "crawl", "spider", "slurp", "facebookexternalhit", "embedly", "preview", "monitor",
               "curl", "wget", "python-requests", "httpx", "go-http-client", "headless", "lighthouse")


def _local_day(moment=None):
    return timezone.localdate(moment or timezone.now(), timezone=timezone.get_default_timezone())


def _day_start(day):
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_default_timezone())


def counts_as_page_view(request, response):
    """An ordinary page a person opened: not a script, a robot or an administrator."""
    if settings.DESKTOP_WORKSHOP or request.method != "GET" or response.status_code != 200:
        return False
    if getattr(response, "streaming", False) or not response.get("Content-Type", "").startswith("text/html"):
        return False
    if request.path.startswith(SKIPPED_PREFIXES):
        return False
    headers = request.headers
    if headers.get("X-Requested-With") == "XMLHttpRequest":
        return False
    # Browsers mark opening a page as "navigate"; fetch() and prefetching are not visits.
    if headers.get("Sec-Fetch-Mode", "navigate") != "navigate" or "prefetch" in (headers.get("Sec-Purpose", "") + headers.get("Purpose", "")).lower():
        return False
    agent = headers.get("User-Agent", "").lower()
    if not agent or any(word in agent for word in ROBOT_WORDS):
        return False
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and (user.is_staff or user.is_superuser):
        return False
    return True


def count_page_view(signed_in, *, day=None):
    """Add one to today's sums. Never stops or slows a page on failure."""
    day = day or _local_day()
    extra = 1 if signed_in else 0
    try:
        if DailyPageViews.objects.filter(day=day).update(pages=F("pages") + 1, signed_in=F("signed_in") + extra):
            return
        try:
            with transaction.atomic():
                DailyPageViews.objects.create(day=day, pages=1, signed_in=extra)
        except IntegrityError:
            DailyPageViews.objects.filter(day=day).update(pages=F("pages") + 1, signed_in=F("signed_in") + extra)
            return
        # A new day: old sums are not needed for ever.
        DailyPageViews.objects.filter(day__lt=day - timedelta(days=KEEP_DAYS)).delete()
    except DatabaseError:
        pass


class PageViewMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            if counts_as_page_view(request, response):
                user = getattr(request, "user", None)
                count_page_view(bool(user is not None and user.is_authenticated))
        except Exception:  # noqa: BLE001 - statistics must never break a page.
            pass
        return response


def overview(now=None):
    """All numbers for Administrasjon → Statistikk."""
    from .models import Party
    from .profiles import PRESENCE_TTL
    from .social_models import Profile
    now = now or timezone.now()
    today = _local_day(now)
    periods = {"today": _day_start(today), "week": _day_start(today - timedelta(days=6)), "month": _day_start(today - timedelta(days=TABLE_DAYS - 1))}
    users = get_user_model().objects.all()
    accounts = users.filter(is_active=True)
    shown_active = Profile.objects.filter(user__is_active=True, show_presence=True)

    def active_since(moment):
        # «Vis når jeg nylig har vært aktiv» on: the last minute on the site.
        # Off: only the last login, which the site keeps anyway.
        return accounts.filter(Q(public_profile__show_presence=True, public_profile__last_active__gte=moment) | Q(last_login__gte=moment)).distinct().count()

    parties = Party.objects.filter(is_test=False)
    days = [today - timedelta(days=index) for index in range(TABLE_DAYS)]
    views = {row.day: row for row in DailyPageViews.objects.filter(day__gte=days[-1], day__lte=today)}
    zone = timezone.get_default_timezone()
    joined = dict(users.filter(date_joined__gte=periods["month"]).annotate(day=TruncDate("date_joined", tzinfo=zone)).values("day").annotate(count=Count("pk")).values_list("day", "count"))
    made = dict(parties.filter(created_at__gte=periods["month"]).annotate(day=TruncDate("created_at", tzinfo=zone)).values("day").annotate(count=Count("pk")).values_list("day", "count"))
    rows = [{"day": day, "pages": views[day].pages if day in views else 0, "signed_in": views[day].signed_in if day in views else 0,
             "new_accounts": joined.get(day, 0), "new_parties": made.get(day, 0)} for day in days]

    def page_sum(start_day):
        total = DailyPageViews.objects.filter(day__gte=start_day, day__lte=today).aggregate(pages=Sum("pages"), signed_in=Sum("signed_in"))
        return {"pages": total["pages"] or 0, "signed_in": total["signed_in"] or 0}

    first = DailyPageViews.objects.order_by("day").values_list("day", flat=True).first()
    return {
        "online": shown_active.filter(last_active__gte=now - PRESENCE_TTL).count(),
        "online_minutes": int(PRESENCE_TTL.total_seconds() // 60),
        "active_day": active_since(now - timedelta(hours=24)),
        "active_week": active_since(now - timedelta(days=7)),
        "accounts": accounts.count(),
        "new_today": users.filter(date_joined__gte=periods["today"]).count(),
        "new_week": users.filter(date_joined__gte=periods["week"]).count(),
        "new_month": users.filter(date_joined__gte=periods["month"]).count(),
        "views_today": page_sum(today), "views_week": page_sum(today - timedelta(days=6)), "views_month": page_sum(days[-1]),
        "counting_since": first,
        "parties_waiting": parties.filter(status="waiting").count(),
        "parties_running": parties.filter(status="running").count(),
        "parties_new_week": parties.filter(created_at__gte=periods["week"]).count(),
        "parties_new_month": parties.filter(created_at__gte=periods["month"]).count(),
        "rows": rows, "table_days": TABLE_DAYS, "most_pages": max([row["pages"] for row in rows] + [1]),
    }
