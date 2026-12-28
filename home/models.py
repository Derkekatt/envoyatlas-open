from django.utils.translation import gettext, gettext_lazy
import uuid

from django.db import models
from django.conf import settings


class MapTemplate(models.Model):
	id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
	owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
	is_shared = models.BooleanField(default=False)
	is_builtin = models.BooleanField(default=False)
	description = models.TextField(blank=True)
	archived_at = models.DateTimeField(null=True, blank=True)
	published_data = models.JSONField(default=dict, blank=True)
	attribution = models.JSONField(default=dict, blank=True)
	name = models.CharField(max_length=100)
	map_data = models.JSONField(default=dict)
	geometry_data = models.JSONField(default=dict, blank=True)
	editor_state = models.JSONField(default=dict, blank=True)
	source_image = models.FileField(upload_to="map_sources/", blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		ordering = ["name"]

	def __str__(self):
		return self.name


class MapImportDraft(models.Model):
	id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
	map_template = models.ForeignKey(MapTemplate, on_delete=models.CASCADE)
	source_image = models.FileField(upload_to="map_import_drafts/")
	preview_data = models.JSONField(default=dict)
	created_at = models.DateTimeField(auto_now_add=True)


class MapVersion(models.Model):
	"""Approved immutable map snapshots; subsequent editing only touches drafts."""
	id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
	map_template = models.ForeignKey(MapTemplate, on_delete=models.PROTECT, related_name="approved_versions")
	version = models.PositiveIntegerField()
	name = models.CharField(max_length=100)
	map_data = models.JSONField(default=dict)
	map_rules = models.JSONField(default=dict)
	geometry_data = models.JSONField(default=dict)
	fingerprint = models.CharField(max_length=64)
	validation = models.JSONField(default=dict)
	completed_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering = ["-version"]
		constraints = [models.UniqueConstraint(fields=["map_template", "version"], name="one_approved_map_version")]

	def save(self, *args, **kwargs):
		if not self._state.adding:
			raise ValueError(gettext('En ferdig kartversjon kan ikke overskrives. Rediger kartutkastet og fullfør en ny versjon.'))
		return super().save(*args, **kwargs)


class GeometryRepairDraft(models.Model):
	"""A repair proposal; the map stays unchanged until explicit acceptance."""
	id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
	map_template = models.ForeignKey(MapTemplate, on_delete=models.CASCADE)
	base_fingerprint = models.CharField(max_length=64)
	preview_data = models.JSONField(default=dict)
	created_at = models.DateTimeField(auto_now_add=True)


class StartSetup(models.Model):
	"""Reusable setup on a frozen map; never changes the source template."""
	id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
	owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
	map_template = models.ForeignKey(MapTemplate, on_delete=models.PROTECT)
	name = models.CharField(max_length=100)
	description = models.TextField(blank=True)
	is_shared = models.BooleanField(default=False)
	is_builtin = models.BooleanField(default=False)
	archived_at = models.DateTimeField(null=True, blank=True)
	published_data = models.JSONField(default=dict, blank=True)
	attribution = models.JSONField(default=dict, blank=True)
	map_name = models.CharField(max_length=100)
	map_rules = models.JSONField(default=dict)
	map_geometry = models.JSONField(default=dict)
	setup_data = models.JSONField(default=dict)
	revision = models.PositiveIntegerField(default=1)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		ordering = ["name", "id"]


class PartyDraft(models.Model):
	id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
	owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
	map_template = models.ForeignKey(MapTemplate, null=True, blank=True, on_delete=models.SET_NULL)
	setup = models.ForeignKey(StartSetup, null=True, blank=True, on_delete=models.SET_NULL)
	step = models.PositiveSmallIntegerField(default=1)
	settings_data = models.JSONField(default=dict)
	password_hash = models.CharField(max_length=256, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)


class Party(models.Model):
	id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
	owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="organized_parties")
	name = models.CharField(max_length=100)
	description = models.TextField(blank=True)
	start_year = models.PositiveIntegerField(default=1901)
	public_spectators = models.BooleanField(default=False)
	map_name = models.CharField(max_length=100)
	setup_name = models.CharField(max_length=100)
	map_snapshot = models.JSONField(default=dict)
	geometry_snapshot = models.JSONField(default=dict)
	setup_snapshot = models.JSONField(default=dict)
	setup_rules = models.JSONField(default=dict)
	access = models.CharField(max_length=16, default="open")
	password_hash = models.CharField(max_length=256, blank=True)
	assignment = models.CharField(max_length=16, default="choose")
	movement_days = models.PositiveIntegerField(default=7)
	retreat_hours = models.PositiveIntegerField(default=48)
	build_hours = models.PositiveIntegerField(default=48)
	registration_deadline = models.DateTimeField()
	start_mode = models.CharField(max_length=16, default="manual")
	victory_sc = models.PositiveIntegerField()
	status = models.CharField(max_length=16, default="waiting")
	started_at = models.DateTimeField(null=True, blank=True)
	phase_deadline = models.DateTimeField(null=True, blank=True)
	position_data = models.JSONField(default=dict)
	rules = models.JSONField(default=dict)
	result = models.JSONField(default=dict)
	territories = models.JSONField(default=dict)
	movement_count = models.PositiveIntegerField(default=0)
	start_selections = models.JSONField(default=dict)
	phase_meta = models.JSONField(default=dict)
	is_test = models.BooleanField(default=False)
	is_official = models.BooleanField(default=False)
	admission_revision = models.PositiveIntegerField(default=0)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	@property
	def result_condition_label(self):
		from django.utils.translation import gettext
		labels = {"sc": gettext("Forsyningssentre"), "territories": gettext("Territorier"),
			"full": gettext("Full kontroll"), "movement_limit": gettext("Bevegelsesgrense"),
			"surrender": gettext("Overgivelse"), "eliminated": gettext("Landet ditt er slått ut"),
			"computer": gettext("Bare datamaskinen er igjen")}
		return " + ".join(labels.get(code, code) for code in self.result.get("condition", "").split("+"))

	class Meta:
		ordering = ["-created_at"]


class PartyParticipant(models.Model):
	party = models.ForeignKey(Party, on_delete=models.CASCADE, related_name="participants")
	user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
	nation = models.CharField(max_length=100, null=True, blank=True)
	joined_at = models.DateTimeField(auto_now_add=True)
	surrendered_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		constraints = [
			models.UniqueConstraint(fields=["party", "user"], name="one_place_per_user_in_party"),
			models.UniqueConstraint(fields=["party", "nation"], name="one_user_per_nation_in_party"),
		]


from .gameplay_models import PartyEvent, PartyOrder, PhaseRecord, TestInitialState, TestSeat  # noqa: E402,F401
from .chat_models import ChatConversation, ChatInvitation, ChatMembership, ChatMessage, ChatSendQuota, PartyChatState  # noqa: E402,F401
from .social_models import FriendshipRequest, PartyInvitation, Profile, UserBlock  # noqa: E402,F401
from .catalog_models import CatalogPreview, CatalogReaction  # noqa: E402,F401
from .account_models import AccountRestriction, AccountSecurity, AccountRateLimit, GoogleIdentity  # noqa: E402,F401
from .support_models import SiteEmailConfiguration, SupportCase, SupportReply  # noqa: E402,F401
from .report_models import ModerationReport, ReportEvidence, ReportNote, ReportAudit  # noqa: E402,F401
from .moderation_models import ModerationAction  # noqa: E402,F401
from .two_factor_models import AdminSecondFactor  # noqa: E402,F401
from .info_models import HelpVideo  # noqa: E402,F401
from .email_factor_models import EmailSecondFactor, EmailSecondFactorChallenge, SecondFactorEmailChange  # noqa: E402,F401
from .map_job_models import MapJob, MapJobQueue  # noqa: E402,F401
from .commitment_models import CommitmentRecord  # noqa: E402,F401
from .cosmetics_models import CosmeticArt, CosmeticArtImage, UserCosmetic  # noqa: E402,F401
from .notification_models import Notification, NotificationMarker, NotificationSettings, PushSubscription  # noqa: E402,F401
from .discord_models import DiscordAccount, DiscordGame, DiscordGuild, DiscordJob, DiscordLinkCode, DiscordPressChannel, DiscordSeat  # noqa: E402,F401
from .stored_layout_models import StoredMapLayout  # noqa: E402,F401
from .site_stats_models import DailyPageViews  # noqa: E402,F401
from .practice_models import PracticeGame  # noqa: E402,F401
