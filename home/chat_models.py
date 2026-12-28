"""Party-scoped text chat; messages stay outside game positions and orders."""
from django.utils.translation import gettext, gettext_lazy
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class PartyChatState(models.Model):
    party = models.OneToOneField("Party", on_delete=models.CASCADE, related_name="chat_state")
    revision = models.PositiveBigIntegerField(default=0)
    closed_at = models.DateTimeField(null=True, blank=True)
    delete_at = models.DateTimeField(null=True, blank=True, db_index=True)
    retention_days = models.PositiveIntegerField(default=30)
    purged_at = models.DateTimeField(null=True, blank=True)


class ChatConversation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    party = models.ForeignKey("Party", on_delete=models.CASCADE, related_name="chat_conversations")
    kind = models.CharField(max_length=8, choices=[("common", gettext_lazy('Felles')), ("private", gettext_lazy('Privat')), ("group", gettext_lazy('Gruppe'))])
    name = models.CharField(max_length=100, blank=True)
    private_key = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_party_chats")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["party", "kind"], condition=Q(kind="common"), name="one_common_chat_per_party"),
            models.UniqueConstraint(fields=["party", "private_key"], condition=~Q(private_key=""), name="one_private_chat_per_pair"),
        ]
        indexes = [models.Index(fields=["party", "updated_at"], name="chat_party_activity")]


class ChatMembership(models.Model):
    conversation = models.ForeignKey(ChatConversation, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    # Keep the old admission ID after PartyParticipant is deleted: a later
    # admission must never resurrect access to a previous group membership.
    participant_id = models.PositiveBigIntegerField()
    role = models.CharField(max_length=8, default="member", choices=[("member", gettext_lazy('Medlem')), ("admin", gettext_lazy('Administrator'))])
    joined_at = models.DateTimeField(default=timezone.now)
    joined_after_id = models.PositiveBigIntegerField(default=0)
    left_at = models.DateTimeField(null=True, blank=True)
    last_read_id = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["conversation", "user"], name="one_chat_membership_per_user")]
        indexes = [models.Index(fields=["user", "left_at"], name="chat_active_membership")]


class ChatMessage(models.Model):
    conversation = models.ForeignKey(ChatConversation, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    sender_nation = models.CharField(max_length=100, blank=True)
    kind = models.CharField(max_length=8, default="message")
    text = models.TextField()
    client_id = models.UUIDField(null=True, blank=True)
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["conversation", "sender", "client_id"], name="deduplicate_chat_retry")]
        indexes = [models.Index(fields=["conversation", "id"], name="chat_messages_cursor"),
                   models.Index(fields=["conversation", "sent_at"], name="chat_messages_membership")]


class ChatInvitation(models.Model):
    conversation = models.ForeignKey(ChatConversation, on_delete=models.CASCADE, related_name="invitations")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="party_chat_invitations")
    participant_id = models.PositiveBigIntegerField()
    inviter = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="sent_party_chat_invitations")
    status = models.CharField(max_length=10, default="pending")
    created_at = models.DateTimeField(default=timezone.now)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "status"], name="chat_pending_invites"),
                   models.Index(fields=["conversation", "user", "created_at"], name="chat_invite_cooldown")]


class ChatSendQuota(models.Model):
    """Small rolling window, globally per user, without activity history."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    window_started_at = models.DateTimeField(default=timezone.now)
    count = models.PositiveIntegerField(default=0)
