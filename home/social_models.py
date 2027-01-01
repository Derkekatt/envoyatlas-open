"""Profiles and opt-in contact links, separate from game snapshots."""
import uuid

from django.conf import settings
from django.db import models


class Profile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE, related_name="public_profile")
    display_name = models.CharField(max_length=80, blank=True)
    avatar = models.FileField(upload_to="profile_avatars/", blank=True)
    show_presence = models.BooleanField(default=True)
    dark_mode = models.BooleanField(default=False)
    last_active = models.DateTimeField(null=True, blank=True)
    # Equipped cosmetics: keys from home/cosmetics.py, "" for none. Ownership
    # is in UserCosmetic. The database default keeps older code able to
    # create profiles if a release is rolled back after the migration.
    frame = models.CharField(max_length=64, blank=True, default="", db_default="")
    tag = models.CharField(max_length=64, blank=True, default="", db_default="")
    pattern = models.CharField(max_length=64, blank=True, default="", db_default="")
    unit = models.CharField(max_length=64, blank=True, default="", db_default="")  # troop art (army and fleet)
    sc = models.CharField(max_length=64, blank=True, default="", db_default="")  # supply centre marker


class FriendshipRequest(models.Model):
    pair_key = models.CharField(max_length=100, unique=True)
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sent_friend_requests")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="received_friend_requests")
    status = models.CharField(max_length=12, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.pair_key = ":".join(str(value) for value in sorted((self.sender_id, self.recipient_id)))
        return super().save(*args, **kwargs)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["sender", "recipient"], name="one_friend_request_direction")]
        indexes = [models.Index(fields=["recipient", "status"], name="friend_recipient_status")]


class UserBlock(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contact_blocks")
    blocked = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="blocked_by_contacts")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "blocked"], name="one_contact_block")]


class PartyInvitation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    party = models.ForeignKey("home.Party", on_delete=models.CASCADE, related_name="social_invitations")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sent_party_invitations")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="party_invitations")
    status = models.CharField(max_length=12, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["party", "recipient"], name="one_party_invite_recipient")]
        indexes = [models.Index(fields=["recipient", "status"], name="party_invite_recipient_status")]
