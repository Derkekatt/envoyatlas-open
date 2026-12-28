"""Discord: linked accounts, servers, games and the job queue (8 December 2026).

The game itself stays on EnvoyAtlas (same engine, rules and history); Discord
is another screen for it. Everything here refers to Discord by its numeric
IDs (snowflakes), never by names, so renaming a channel or a role on Discord
breaks nothing.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class DiscordAccount(models.Model):
    """An EnvoyAtlas account linked to one Discord user."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="discord_account")
    discord_id = models.CharField(max_length=24, unique=True)
    username = models.CharField(max_length=64, blank=True)
    linked_at = models.DateTimeField(default=timezone.now)
    # Direct messages fail if the person blocks them; then we stop trying.
    direct_messages = models.BooleanField(default=True)
    # Made with one click from Discord (no password); deleted from Discord too.
    created_from_discord = models.BooleanField(default=False)


class DiscordLinkCode(models.Model):
    """A one-time link that proves who someone is on Discord.

    Created from a signed Discord interaction and shown only to that person.
    The address holds a random code; only its hash is stored. "link" connects
    a site account to the Discord user; "login" opens the site as the account
    that is already linked."""
    code_hash = models.CharField(max_length=64, unique=True)
    purpose = models.CharField(max_length=8, default="link")
    discord_id = models.CharField(max_length=24)
    username = models.CharField(max_length=64, blank=True)
    guild_id = models.CharField(max_length=24, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)


class DiscordGuild(models.Model):
    """A Discord server where the bot is set up."""
    guild_id = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=100, blank=True)
    # Language for messages the bot posts in shared channels.
    language = models.CharField(max_length=8, default="nb")
    category_id = models.CharField(max_length=24, blank=True)
    lobby_channel_id = models.CharField(max_length=24, blank=True)
    set_up_by = models.CharField(max_length=24, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)


class DiscordGame(models.Model):
    """An EnvoyAtlas game played on a Discord server."""
    party = models.OneToOneField("Party", on_delete=models.CASCADE, related_name="discord_game")
    guild = models.ForeignKey(DiscordGuild, on_delete=models.CASCADE, related_name="games")
    # Only members of the server can join from Discord; the site refuses.
    server_only = models.BooleanField(default=True)
    lobby_channel_id = models.CharField(max_length=24, blank=True)
    lobby_message_id = models.CharField(max_length=24, blank=True)
    category_id = models.CharField(max_length=24, blank=True)
    map_channel_id = models.CharField(max_length=24, blank=True)
    public_channel_id = models.CharField(max_length=24, blank=True)
    voice_channel_id = models.CharField(max_length=24, blank=True)
    # The last phase that was announced, so each phase is posted once, and
    # the last processed phase (PhaseRecord) whose results were posted.
    announced_phase = models.CharField(max_length=200, blank=True)
    posted_record = models.PositiveBigIntegerField(default=0)
    finished_posted = models.BooleanField(default=False)
    created_by = models.CharField(max_length=24, blank=True)
    created_at = models.DateTimeField(default=timezone.now)


class DiscordSeat(models.Model):
    """One player's private order channel in a Discord game."""
    game = models.ForeignKey(DiscordGame, on_delete=models.CASCADE, related_name="seats")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="discord_seats")
    nation = models.CharField(max_length=100)
    channel_id = models.CharField(max_length=24, blank=True)
    panel_message_id = models.CharField(max_length=24, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["game", "nation"], name="one_discord_seat_per_nation")]


class DiscordPressChannel(models.Model):
    """A private text (and voice) channel between some players."""
    game = models.ForeignKey(DiscordGame, on_delete=models.CASCADE, related_name="press_channels")
    name = models.CharField(max_length=100)
    nations = models.JSONField(default=list)
    channel_id = models.CharField(max_length=24, blank=True)
    voice_channel_id = models.CharField(max_length=24, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)


class DiscordJob(models.Model):
    """Work for the game worker: Discord calls that may take more than the
    three seconds Discord waits for an answer (channels, map pictures)."""
    kind = models.CharField(max_length=40)
    data = models.JSONField(default=dict)
    # Makes a job happen once, for example "phase:<party>:<phase>".
    key = models.CharField(max_length=200, unique=True, null=True, blank=True)
    run_after = models.DateTimeField(default=timezone.now)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    done_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=300, blank=True)

    class Meta:
        indexes = [models.Index(fields=["done_at", "run_after"], name="discord_job_due")]
