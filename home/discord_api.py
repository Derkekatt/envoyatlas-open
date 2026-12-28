"""Talking to Discord without extra packages (8 December 2026).

- Discord signs every interaction (command, button, menu) with the
  application's Ed25519 key; ``verify`` checks it before anything is read.
- The bot's own calls go to discord.com only, with the bot token, over HTTPS.
  Pictures are sent as multipart uploads.
- Rate limits: a short wait is retried once; a longer one raises
  ``DiscordError`` so the job is tried again later.
"""
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.conf import settings

logger = logging.getLogger(__name__)

API = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://envoyatlas.site, 1)"
# Interaction timestamps older than this are refused (replays).
MAX_AGE_SECONDS = 300

# Permission bits (https://discord.com/developers/docs/topics/permissions).
ADMINISTRATOR = 1 << 3
MANAGE_CHANNELS = 1 << 4
MANAGE_GUILD = 1 << 5
ADD_REACTIONS = 1 << 6
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
EMBED_LINKS = 1 << 14
ATTACH_FILES = 1 << 15
READ_MESSAGE_HISTORY = 1 << 16
CONNECT = 1 << 20
SPEAK = 1 << 21
MANAGE_ROLES = 1 << 28
USE_APPLICATION_COMMANDS = 1 << 31

TALK = VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY | ATTACH_FILES | EMBED_LINKS | ADD_REACTIONS | USE_APPLICATION_COMMANDS
VOICE = VIEW_CHANNEL | CONNECT | SPEAK
# What the bot asks for when a server adds it.
BOT_PERMISSIONS = TALK | MANAGE_CHANNELS | MANAGE_ROLES | CONNECT | SPEAK

TEXT_CHANNEL, VOICE_CHANNEL, CATEGORY = 0, 2, 4


class DiscordError(Exception):
    def __init__(self, status, message="", *, code=None, retry_after=None):
        self.status, self.code, self.retry_after = status, code, retry_after
        super().__init__(f"Discord {status}: {message}"[:300])


def enabled():
    return bool(settings.DISCORD_APPLICATION_ID and settings.DISCORD_PUBLIC_KEY and settings.DISCORD_BOT_TOKEN)


def verify(signature, timestamp, body, *, now=None):
    """True only for a fresh request signed by Discord for this application."""
    key = settings.DISCORD_PUBLIC_KEY
    if not key or not signature or not timestamp:
        return False
    try:
        sent = int(timestamp)
        if abs((now if now is not None else time.time()) - sent) > MAX_AGE_SECONDS:
            return False
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(bytes.fromhex(signature), timestamp.encode() + body)
    except (ValueError, InvalidSignature):
        return False
    return True


def install_url():
    """The address a server administrator opens to add the bot."""
    return (f"https://discord.com/oauth2/authorize?client_id={settings.DISCORD_APPLICATION_ID}"
            f"&permissions={BOT_PERMISSIONS}&integration_type=0&scope=bot+applications.commands")


def _multipart(payload, files):
    boundary = "envoyatlas" + secrets.token_hex(12)
    parts = [(f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
              'Content-Type: application/json\r\n\r\n').encode() + json.dumps(payload).encode() + b"\r\n"]
    for index, (name, data, content_type) in enumerate(files):
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="files[{index}]"; filename="{name}"\r\n'
                      f"Content-Type: {content_type}\r\n\r\n").encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def call(method, path, payload=None, *, files=None, reason="", authorize=True, timeout=15):
    """One call to Discord's API; returns the decoded JSON (or None)."""
    if not path.startswith("/"):
        raise ValueError("Discord paths start with /")
    headers = {"User-Agent": USER_AGENT}
    if authorize:
        headers["Authorization"] = "Bot " + settings.DISCORD_BOT_TOKEN
    if reason:
        headers["X-Audit-Log-Reason"] = urllib.parse.quote(reason[:200])
    if files:
        body, headers["Content-Type"] = _multipart(payload or {}, files)
    elif payload is not None:
        body, headers["Content-Type"] = json.dumps(payload).encode(), "application/json"
    else:
        body = None
    for attempt in range(2):
        request = urllib.request.Request(API + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                detail = json.loads(raw) if raw else {}
            except ValueError:
                detail = {}
            if error.code == 429:
                wait = float(detail.get("retry_after") or error.headers.get("Retry-After") or 1)
                if attempt == 0 and wait <= 3:
                    time.sleep(wait)
                    continue
                raise DiscordError(429, "rate limited", retry_after=wait) from None
            raise DiscordError(error.code, str(detail.get("message", ""))[:200], code=detail.get("code")) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise DiscordError(0, type(error).__name__) from None
    raise DiscordError(429, "rate limited")


# Small helpers ---------------------------------------------------------------

def send_message(channel_id, payload, *, files=None):
    return call("POST", f"/channels/{channel_id}/messages", payload, files=files)


def edit_message(channel_id, message_id, payload, *, files=None):
    return call("PATCH", f"/channels/{channel_id}/messages/{message_id}", payload, files=files)


def create_channel(guild_id, name, *, kind=TEXT_CHANNEL, parent_id="", overwrites=None, topic="", reason=""):
    payload = {"name": name[:100], "type": kind}
    if parent_id:
        payload["parent_id"] = parent_id
    if overwrites is not None:
        payload["permission_overwrites"] = overwrites
    if topic and kind == TEXT_CHANNEL:
        payload["topic"] = topic[:1024]
    return call("POST", f"/guilds/{guild_id}/channels", payload, reason=reason)


def edit_channel(channel_id, payload, *, reason=""):
    return call("PATCH", f"/channels/{channel_id}", payload, reason=reason)


def delete_channel(channel_id, *, reason=""):
    return call("DELETE", f"/channels/{channel_id}", reason=reason)


def set_member_overwrite(channel_id, user_id, allow, deny=0):
    return call("PUT", f"/channels/{channel_id}/permissions/{user_id}", {"type": 1, "allow": str(allow), "deny": str(deny)})


def direct_message_channel(user_id):
    return call("POST", "/users/@me/channels", {"recipient_id": str(user_id)})["id"]


def edit_original(interaction_token, payload, *, files=None):
    return call("PATCH", f"/webhooks/{settings.DISCORD_APPLICATION_ID}/{interaction_token}/messages/@original",
                payload, files=files, authorize=False)


def follow_up(interaction_token, payload, *, files=None):
    return call("POST", f"/webhooks/{settings.DISCORD_APPLICATION_ID}/{interaction_token}", payload, files=files, authorize=False)


def private_overwrites(guild_id, member_ids, *, voice=False):
    """Hidden from everyone except the bot and the given members."""
    allow = VOICE | TALK if voice else TALK
    rows = [{"id": str(guild_id), "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
            {"id": str(settings.DISCORD_APPLICATION_ID), "type": 1, "allow": str(allow | MANAGE_CHANNELS), "deny": "0"}]
    rows += [{"id": str(member), "type": 1, "allow": str(allow), "deny": "0"} for member in dict.fromkeys(member_ids) if member]
    return rows
