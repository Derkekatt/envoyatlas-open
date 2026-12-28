"""Private support access, non-disclosing delivery and administrator mail setup."""
from datetime import timedelta
import hashlib
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.test import override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .testing_helpers import VerifiedAdminClient
from .account_models import AccountRestriction, AccountSecurity
from .account_security import send_verification
from .site_email import delivery_mode, send_system_mail
from .support_models import SiteEmailConfiguration, SupportCase, SupportReply
from .support_service import create_case, notify_case


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SupportTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model().objects
        self.owner = users.create_user("support-owner")
        self.other = users.create_user("support-other")
        self.admin = users.create_superuser("support-admin", "", None)
        self.payload = {"subject": "Help with a saved game", "category": "technical",
                        "message": "A private support description.", "email": "", "website": ""}

    def case(self, user=None, **changes):
        values = {"subject": "Private case", "category": "account", "message": "Private body",
                  "contact_email": "owner@example.invalid"}
        values.update(changes)
        return create_case(user or self.owner, **values)[0]

    def config(self, **changes):
        values = {"site_name": "EnvoyAtlas", "public_support_email": "public@example.invalid",
                  "support_notification_email": "notification@example.invalid", "from_email": "sender@example.invalid",
                  "from_name": "EnvoyAtlas mail", "reply_to_email": "reply@example.invalid"}
        values.update(changes)
        return SiteEmailConfiguration.objects.create(**values)

    def test_support_is_saved_even_when_delivery_is_not_configured(self):
        self.client.force_login(self.owner)
        with patch("home.support_service.send_system_mail") as send:
            response = self.client.post(reverse("support_home"), self.payload)
        self.assertEqual(response.status_code, 302)
        case = SupportCase.objects.get()
        self.assertEqual(case.email_status, "not_configured")
        send.assert_not_called()
        self.assertContains(self.client.get(response.url), case.case_number)
        self.assertContains(self.client.get(response.url), "ikke konfigurert")

    def test_notification_failure_does_not_rollback_case_or_disclose_message_in_logs(self):
        self.config()
        self.client.force_login(self.owner)
        with patch("home.support_service.send_system_mail", side_effect=RuntimeError("PRIVATE-TRANSPORT-CREDENTIAL")):
            with self.assertLogs("home.support_service", level="ERROR") as recorded:
                response = self.client.post(reverse("support_home"), self.payload)
        case = SupportCase.objects.get()
        self.assertEqual(case.email_status, "failed")
        self.assertEqual(case.message, self.payload["message"])
        self.assertContains(self.client.get(response.url), "feilet")
        logs = " ".join(recorded.output)
        self.assertNotIn(self.payload["message"], logs)
        self.assertNotIn("PRIVATE-TRANSPORT-CREDENTIAL", logs)

    def test_notification_excludes_private_content_and_uses_separate_recipient(self):
        self.config()
        case = self.case(message="Highly private message", subject="Highly private subject")
        notify_case(case)
        self.assertEqual(len(mail.outbox), 1)
        notification = mail.outbox[0]
        self.assertEqual(notification.to, ["notification@example.invalid"])
        self.assertNotIn(case.message, notification.body)
        self.assertNotIn(case.subject, notification.subject)
        self.assertNotIn(case.contact_email, notification.body)
        self.assertIn(case.case_number, notification.body)
        self.assertEqual(notification.from_email, "EnvoyAtlas mail <sender@example.invalid>")
        self.assertEqual(notification.reply_to, [case.contact_email])
        self.assertEqual(case.email_status, "test")

    def test_owner_can_read_and_reply_but_other_users_and_guests_cannot(self):
        case = self.case()
        url = reverse("support_case", args=[case.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {"body": "intrusion"}).status_code, 404)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(url), case.message)
        self.assertEqual(self.client.post(url, {"body": "Owner follow-up"}).status_code, 302)
        self.assertEqual(case.replies.get().author_id, self.owner.pk)

    def test_internal_notes_are_only_visible_in_authorized_support_view(self):
        case = self.case()
        SupportReply.objects.create(case=case, author=self.admin, body="INTERNAL-DO-NOT-PUBLISH", internal=True)
        SupportReply.objects.create(case=case, author=self.admin, body="Public reply", internal=False)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("support_case", args=[case.pk]))
        self.assertContains(response, "Public reply")
        self.assertNotContains(response, "INTERNAL-DO-NOT-PUBLISH")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("support_admin_case", args=[case.pk])), "INTERNAL-DO-NOT-PUBLISH")

    def test_case_owner_cannot_forge_internal_note_assignee_or_case_status(self):
        case = self.case()
        self.client.force_login(self.owner)
        response = self.client.post(reverse("support_case", args=[case.pk]), {
            "body": "Owner reply", "internal": "on", "status": "closed", "assign": "on"})
        self.assertEqual(response.status_code, 302)
        reply = case.replies.get()
        self.assertFalse(reply.internal)
        self.assertEqual(reply.author_id, self.owner.pk)
        case.refresh_from_db()
        self.assertEqual(case.status, "new")
        self.assertIsNone(case.assigned_to_id)

    def test_private_support_pages_disable_browser_and_shared_caching(self):
        case = self.case()
        self.client.force_login(self.owner)
        for url in [reverse("support_home"), reverse("support_case", args=[case.pk])]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers.get("Cache-Control", ""))
        self.client.force_login(self.admin)
        response = self.client.get(reverse("support_admin_case", args=[case.pk]))
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))

    def test_support_operator_requires_staff_and_permission(self):
        case = self.case()
        urls = [reverse("support_admin"), reverse("support_admin_case", args=[case.pk])]
        self.client.force_login(self.other)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.other.is_staff = True
        self.other.save(update_fields=["is_staff"])
        self.client.force_login(self.other)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.other.user_permissions.add(Permission.objects.get(codename="handle_support", content_type__app_label="home"))
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200)
        self.other.is_staff = False
        self.other.save(update_fields=["is_staff"])
        self.assertEqual(self.client.get(urls[0]).status_code, 403)

    def test_support_administrator_can_assign_reply_and_close(self):
        case = self.case()
        self.client.force_login(self.admin)
        response = self.client.post(reverse("support_admin_case", args=[case.pk]), {
            "body": "PRIVATE-OPERATOR-NOTE", "internal": "on", "status": "closed", "assign": "on"})
        self.assertEqual(response.status_code, 302)
        case.refresh_from_db()
        self.assertEqual(case.status, "closed")
        self.assertEqual(case.assigned_to_id, self.admin.pk)
        self.assertTrue(case.replies.get().internal)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse("support_case", args=[case.pk]), {"body": "Need more help"}).status_code, 302)
        case.refresh_from_db()
        self.assertEqual(case.status, "working")

    def test_guest_case_ownership_is_session_bound_even_for_identical_email_and_text(self):
        first, second = Client(), Client()
        payload = {**self.payload, "email": "shared@example.invalid"}
        created = first.post(reverse("support_home"), payload)
        case = SupportCase.objects.get()
        SupportReply.objects.create(case=case, author=self.admin, body="FIRST-SESSION-PRIVATE-REPLY")
        self.assertEqual(second.get(created.url).status_code, 404)
        duplicate = second.post(reverse("support_home"), payload)
        self.assertEqual(duplicate.status_code, 302)
        self.assertNotEqual(duplicate.url, created.url)
        self.assertEqual(SupportCase.objects.count(), 2)
        self.assertNotContains(second.get(duplicate.url), "FIRST-SESSION-PRIVATE-REPLY")
        same_session = first.post(reverse("support_home"), payload)
        self.assertEqual(same_session.url, created.url)
        self.assertEqual(SupportCase.objects.count(), 2)

    def test_guest_needs_valid_email_and_honeypot_blocks_creation(self):
        self.assertEqual(self.client.post(reverse("support_home"), self.payload).status_code, 400)
        self.assertEqual(self.client.post(reverse("support_home"), {**self.payload, "email": "not-an-email"}).status_code, 400)
        self.assertEqual(self.client.post(reverse("support_home"), {
            **self.payload, "email": "guest@example.invalid", "website": "autofilled"}).status_code, 400)
        self.assertFalse(SupportCase.objects.exists())

    def test_repeated_authenticated_case_is_not_duplicated_or_renotified(self):
        self.config()
        self.client.force_login(self.owner)
        first = self.client.post(reverse("support_home"), self.payload)
        second = self.client.post(reverse("support_home"), self.payload)
        self.assertEqual(first.url, second.url)
        self.assertEqual(SupportCase.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_support_rate_limit_blocks_sixth_distinct_case(self):
        self.client.force_login(self.owner)
        for number in range(5):
            response = self.client.post(reverse("support_home"), {**self.payload, "subject": f"Support {number}"})
            self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post(reverse("support_home"), {
            **self.payload, "subject": "Sixth request"}).status_code, 400)
        self.assertEqual(SupportCase.objects.count(), 5)

    def test_restricted_and_unverified_users_can_still_request_private_support(self):
        for user in [self.owner, self.other]:
            if user == self.owner:
                AccountRestriction.objects.create(user=user, kind="banned", reason="Test appeal")
            else:
                AccountSecurity.objects.create(user=user, requires_email_verification=True)
            client = Client()
            client.force_login(user)
            response = client.post(reverse("support_home"), {**self.payload, "subject": f"Help {user.pk}"})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(client.get(response.url).status_code, 200)
            self.assertTrue(SupportCase.objects.filter(user=user).exists())

    def test_support_and_configuration_post_require_csrf(self):
        client = VerifiedAdminClient(enforce_csrf_checks=True)
        self.assertEqual(client.post(reverse("support_home"), {
            **self.payload, "email": "guest@example.invalid"}).status_code, 403)
        client.force_login(self.admin)
        self.assertEqual(client.post(reverse("site_email_settings"), {"action": "save"}).status_code, 403)
        self.assertFalse(SupportCase.objects.exists())
        self.assertFalse(SiteEmailConfiguration.objects.exists())

    def test_email_settings_are_superuser_only_and_ignore_verification_fields_from_form(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("site_email_settings")).status_code, 403)
        self.other.is_staff = True
        self.other.save(update_fields=["is_staff"])
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(reverse("site_email_settings"), {"action": "test"}).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.post(reverse("site_email_settings"), {
            "action": "save", "site_name": "EnvoyAtlas", "from_email": "new@example.invalid",
            "from_name": "Site", "outbound_verified_at": "2026-10-16", "test_digest": "forged"})
        self.assertEqual(response.status_code, 302)
        row = SiteEmailConfiguration.objects.get()
        self.assertIsNone(row.outbound_verified_at)
        self.assertEqual(row.test_digest, "")
        self.assertEqual(row.updated_by_id, self.admin.pk)

    def test_local_backend_never_verifies_real_email_delivery(self):
        self.config()
        self.client.force_login(self.admin)
        with patch("home.support_views.send_system_mail") as send:
            self.assertEqual(self.client.post(reverse("site_email_settings"), {
                "action": "test", "test_recipient": "recipient@example.invalid"}).status_code, 302)
        send.assert_not_called()
        row = SiteEmailConfiguration.objects.get()
        self.assertIsNone(row.outbound_verified_at)
        self.assertEqual(row.test_digest, "")

    def test_invalid_test_recipient_is_rejected_without_server_error(self):
        self.config()
        self.client.force_login(self.admin)
        response = self.client.post(reverse("site_email_settings"), {"action": "test", "test_recipient": "bad-address"})
        self.assertIn(response.status_code, [302, 400])
        self.assertIsNone(SiteEmailConfiguration.objects.get().outbound_verified_at)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST="smtp.example.invalid",
        EMAIL_HOST_USER="isolated-smtp-user", EMAIL_HOST_PASSWORD="isolated-test-only", EMAIL_EXTERNAL_DELIVERY=True,
        EMAIL_PORT=587, EMAIL_USE_TLS=True, EMAIL_USE_SSL=False)
    def test_test_receipt_confirmation_expires_is_single_use_and_settings_changes_invalidate_it(self):
        row = self.config()
        self.client.force_login(self.admin)
        url = reverse("site_email_settings")
        with patch("home.support_views.send_system_mail", return_value="provider") as send:
            response = self.client.post(url, {"action": "test", "test_recipient": "receiver@example.invalid"})
        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertTrue(row.test_digest)
        self.assertIsNone(row.outbound_verified_at)
        self.assertTrue(send.call_args.kwargs["sensitive"])
        code = send.call_args.args[1].split("\n\n")[-1].strip()
        self.assertEqual(hashlib.sha256(code.encode()).hexdigest(), row.test_digest)
        self.assertEqual(self.client.post(url, {"action": "confirm", "receipt_code": "wrong"}).status_code, 302)
        row.refresh_from_db()
        self.assertIsNone(row.outbound_verified_at)
        self.assertEqual(self.client.post(url, {"action": "confirm", "receipt_code": code}).status_code, 302)
        row.refresh_from_db()
        self.assertIsNotNone(row.outbound_verified_at)
        verified = row.outbound_verified_at
        self.client.post(url, {"action": "confirm", "receipt_code": code})
        row.refresh_from_db()
        self.assertEqual(row.outbound_verified_at, verified)
        self.client.post(url, {"action": "save", "site_name": "Changed", "from_email": "changed@example.invalid"})
        row.refresh_from_db()
        self.assertIsNone(row.outbound_verified_at)
        row.test_digest = hashlib.sha256(code.encode()).hexdigest()
        row.test_sent_at = timezone.now() - timedelta(minutes=31)
        row.save()
        self.client.post(url, {"action": "confirm", "receipt_code": code})
        row.refresh_from_db()
        self.assertIsNone(row.outbound_verified_at)

    def test_verification_and_password_reset_use_site_sender_and_reply_to(self):
        self.config()
        self.owner.email = "verified-owner@example.invalid"
        self.owner.set_password("temporary-isolated-test-only-long-passphrase")
        self.owner.save()
        AccountSecurity.objects.create(user=self.owner, email_verified_at=timezone.now())
        send_verification(self.owner, "replacement@example.invalid")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[-1].from_email, "EnvoyAtlas mail <sender@example.invalid>")
        self.assertEqual(mail.outbox[-1].reply_to, ["reply@example.invalid"])
        self.assertNotIn("verified-owner@example.invalid", mail.outbox[-1].body)
        self.assertEqual(self.client.post(reverse("password_reset"), {"email": self.owner.email}).status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[-1].from_email, "EnvoyAtlas mail <sender@example.invalid>")
        self.assertEqual(mail.outbox[-1].reply_to, ["reply@example.invalid"])

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend", EMAIL_EXTERNAL_DELIVERY=False)
    def test_unconfigured_custom_backend_does_not_dispatch_or_claim_delivery(self):
        self.config()
        self.assertEqual(delivery_mode(), "not_configured")
        with patch("home.site_email.EmailMessage") as message:
            with self.assertRaises(ValueError):
                send_system_mail("Subject", "Body", ["recipient@example.invalid"])
        message.assert_not_called()

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST="smtp.example.invalid",
        EMAIL_HOST_USER="isolated-smtp-user", EMAIL_HOST_PASSWORD="isolated-test-only", EMAIL_EXTERNAL_DELIVERY=True,
        EMAIL_PORT=587, EMAIL_USE_TLS=True, EMAIL_USE_SSL=False)
    def test_configuration_edit_during_test_send_cannot_be_overwritten_or_verified(self):
        row = self.config()
        self.client.force_login(self.admin)

        def concurrent_edit(*args, **kwargs):
            SiteEmailConfiguration.objects.filter(pk=row.pk).update(
                from_email="concurrently-changed@example.invalid", updated_at=timezone.now(),
                test_digest="", test_sent_at=None, outbound_verified_at=None)
            return "provider"

        with patch("home.support_views.send_system_mail", side_effect=concurrent_edit):
            self.assertEqual(self.client.post(reverse("site_email_settings"), {
                "action": "test", "test_recipient": "recipient@example.invalid"}).status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.from_email, "concurrently-changed@example.invalid")
        self.assertEqual(row.test_digest, "")
        self.assertIsNone(row.outbound_verified_at)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST="smtp.example.invalid",
        EMAIL_HOST_USER="isolated-smtp-user", EMAIL_HOST_PASSWORD="isolated-test-only", EMAIL_EXTERNAL_DELIVERY=True,
        EMAIL_PORT=587, EMAIL_USE_TLS=True, EMAIL_USE_SSL=False)
    def test_configuration_edit_during_receipt_confirmation_cannot_resurrect_old_receipt(self):
        row = self.config(test_digest=hashlib.sha256(b"test-receipt").hexdigest(), test_sent_at=timezone.now())
        self.client.force_login(self.admin)

        def concurrent_edit(*args, **kwargs):
            SiteEmailConfiguration.objects.filter(pk=row.pk).update(
                from_email="changed-while-confirming@example.invalid", updated_at=timezone.now(),
                test_digest="", test_sent_at=None, outbound_verified_at=None)
            return True

        with patch("home.support_views.constant_time_compare", side_effect=concurrent_edit):
            self.assertEqual(self.client.post(reverse("site_email_settings"), {
                "action": "confirm", "receipt_code": "test-receipt"}).status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.from_email, "changed-while-confirming@example.invalid")
        self.assertIsNone(row.outbound_verified_at)

    def test_support_post_requires_no_external_email_or_account_administration_permission(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("support_home"), {
            **self.payload, "internal": "on", "assigned_to": self.admin.pk, "status": "closed"})
        self.assertEqual(response.status_code, 302)
        case = SupportCase.objects.get()
        self.assertIsNone(case.assigned_to_id)
        self.assertEqual(case.status, "new")
        self.assertEqual(case.replies.count(), 0)
