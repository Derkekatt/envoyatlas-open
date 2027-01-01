"""Times in the reader's own time (29 December 2026).

Every time is stored in UTC. A page is sent with the Norwegian time, and the
reader's browser turns it into their own (static/home/local-time.js). The
browser knows its time zone by itself. It is never sent to the site, and
nothing is stored about where a player is. Without JavaScript the Norwegian
time stays, so a deadline always says whose time it is.

An e-mail cannot do this. It gives the Norwegian time and its distance from
UTC, so that the reader can work out their own.
"""
import re
from datetime import datetime, timedelta, timezone as fixed_zones

from django import forms
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import format_html
from django.utils.translation import gettext

# How a deadline is written in a stored game notice (home/system_messages.py).
NOTICE_TIME = re.compile(r"\b(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}) \(Europe/Oslo\)")


def moment(value):
    """A time that knows its zone, from a time or from text; otherwise None."""
    if isinstance(value, str):
        try:
            value = parse_datetime(value.strip())
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return timezone.make_aware(value) if timezone.is_naive(value) else value


def instant(value):
    """The moment itself, for the browser: «2026-12-29T16:00:00Z»."""
    return value.astimezone(fixed_zones.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def norwegian(value):
    return timezone.localtime(value).strftime("%d.%m.%Y %H:%M")


def norwegian_with_offset(value):
    """For e-mails and plain messages: «29.12.2026 17:00 (norsk tid, UTC+1)»."""
    hours = timezone.localtime(value).utcoffset() // timedelta(hours=1)
    return gettext('%(time)s (norsk tid, UTC%(offset)s)') % {"time": norwegian(value), "offset": f"{hours:+d}"}


def time_tag(value, label=True):
    """A time on a page. ``label`` says whose time it is; a deadline needs it."""
    value = moment(value)
    if value is None:
        return ""
    text = norwegian(value)
    return format_html('<time datetime="{}" data-local-time="{}">{}</time>', instant(value),
                       "labelled" if label else "plain", gettext('%(time)s (norsk tid)') % {"time": text} if label else text)


def notice_times(text):
    """The times inside a stored game notice, for the reader's browser to replace."""
    found = []
    for match in NOTICE_TIME.finditer(text or ""):
        try:
            naive = datetime.strptime(match[1], "%d.%m.%Y %H:%M")
        except ValueError:
            continue
        found.append({"text": match[0], "at": instant(timezone.make_aware(naive))})
    return found


class OwnTimeInput(forms.DateTimeInput):
    """A date and time that the user writes in their own time.

    The field holds Norwegian time. The browser shows the reader's own instead
    and sends back the moment itself, which every DateTimeField understands.
    """
    input_type = "datetime-local"

    def __init__(self, attrs=None):
        super().__init__(attrs=attrs, format="%Y-%m-%dT%H:%M")

    def format_value(self, value):
        known = moment(value)
        return super().format_value(timezone.localtime(known).replace(tzinfo=None) if known else value)

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        known = moment(value)
        context["widget"]["attrs"]["data-local-input"] = instant(known) if known else ""
        return context
