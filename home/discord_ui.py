"""Building Discord messages: buttons, menus and replies (8 December 2026).

Discord's limits are kept here: 2000 characters of text, 25 choices in a
menu, 100 characters in labels, values and button IDs, and 5 rows.
"""
from django.conf import settings

EPHEMERAL = 64
PRIMARY, SECONDARY, SUCCESS, DANGER, LINK = 1, 2, 3, 4, 5
NO_MENTIONS = {"parse": []}


def language_for(locale):
    """Norwegian for Discord's Norwegian ("no"), British English otherwise."""
    return "nb" if str(locale or "").lower() in {"no", "nb", "nn", "nb-no", "nn-no"} else "en-gb"


def site(path):
    return settings.ACCOUNT_SITE_URL.rstrip("/") + path


def colour(value, default=0x2C6E7F):
    try:
        return int(str(value).lstrip("#")[:6], 16)
    except ValueError:
        return default


def timestamp(moment, style="R"):
    """Discord shows this in each reader's own time zone and language."""
    return f"<t:{int(moment.timestamp())}:{style}>" if moment else ""


def _short(text, limit=100):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def button(label, custom_id=None, *, style=SECONDARY, url=None, disabled=False):
    item = {"type": 2, "label": _short(label, 80), "style": LINK if url else style}
    if url:
        item["url"] = url
    else:
        if len(custom_id) > 100:
            raise ValueError("custom_id too long")
        item["custom_id"] = custom_id
    if disabled:
        item["disabled"] = True
    return item


def row(*items):
    items = [item for item in items if item]
    return {"type": 1, "components": items[:5]} if items else None


def rows(*items):
    return [item for item in items if item][:5]


def select(custom_id, options, placeholder, *, min_values=1, max_values=1, disabled=False):
    """A menu of at most 25 choices: [{"label", "value", "description"?}]."""
    if len(custom_id) > 100:
        raise ValueError("custom_id too long")
    shown = []
    for option in options[:25]:
        item = {"label": _short(option["label"]), "value": str(option["value"])[:100]}
        if option.get("description"):
            item["description"] = _short(option["description"])
        if option.get("default"):
            item["default"] = True
        shown.append(item)
    menu = {"type": 3, "custom_id": custom_id, "options": shown, "placeholder": _short(placeholder, 150),
            "min_values": min(min_values, len(shown)), "max_values": max(1, min(max_values, len(shown)))}
    if disabled or not shown:
        menu["disabled"] = True
        if not shown:
            menu["options"] = [{"label": "-", "value": "-"}]
    return {"type": 1, "components": [menu]}


def page(options, offset, more_label):
    """25 choices at most: the last one moves to the next page."""
    offset = max(0, int(offset or 0))
    chunk = options[offset:offset + 25]
    if len(options) - offset > 25:
        chunk = options[offset:offset + 24] + [{"label": more_label, "value": f"__page:{offset + 24}"}]
    elif offset:
        chunk = options[offset:offset + 24] + [{"label": more_label, "value": "__page:0"}]
    return chunk


def message(content="", *, embeds=None, components=None, mention=None):
    """The body of a message the bot posts or edits."""
    data = {"content": str(content or "")[:2000], "allowed_mentions": {"parse": [], "users": [str(mention)]} if mention else NO_MENTIONS}
    if embeds is not None:
        data["embeds"] = embeds[:10]
    if components is not None:
        data["components"] = [item for item in components if item][:5]
    return data


def reply(content="", *, embeds=None, components=None, ephemeral=True, update=False):
    """An answer to an interaction: a new message, or the clicked one updated."""
    data = message(content, embeds=embeds, components=components if components is not None else [])
    if ephemeral and not update:
        data["flags"] = EPHEMERAL
    return {"type": 7 if update else 4, "data": data}


def deferred(*, ephemeral=True, update=False):
    """"Thinking…": the real answer follows from the game worker."""
    if update:
        return {"type": 6}
    return {"type": 5, "data": {"flags": EPHEMERAL} if ephemeral else {}}


def embed(title="", description="", *, colour_value=None, url=None, fields=None, footer=""):
    item = {"title": _short(title, 256), "description": str(description or "")[:4096]}
    if colour_value is not None:
        item["color"] = colour_value
    if url:
        item["url"] = url
    if fields:
        item["fields"] = [{"name": _short(name, 256), "value": _short(value, 1024) or "-", "inline": inline}
                          for name, value, inline in fields[:25]]
    if footer:
        item["footer"] = {"text": _short(footer, 2048)}
    return item
