"""Verification/recovery privacy, legacy transition, bans and short-lived limits."""
from datetime import timedelta
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.conf import settings
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .testing_helpers import VerifiedAdminClient
from .account_models import AccountRateLimit, AccountRestriction, AccountSecurity
from .account_security import (active_restriction, confirm_verification, consume_limit, create_registered_user,
                               needs_verification, prepare_verification, restrict_account,
                               send_verification, verification_row)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   ACCOUNT_SITE_URL="http://127.0.0.1:8001", PASSWORD_RESET_TIMEOUT=3600)
class AccountSecurityTests(TestCase):
    client_class = VerifiedAdminClient

    password = "Independent-and-long-test-password!874"

    def setUp(self):
        self.user = get_user_model().objects.create_user("ordinary", password=self.password)

    def token(self, user=None, address="private@example.invalid"):
        return prepare_verification(user or self.user, address)[1]

    def test_new_registration_requires_email_and_verification_without_granting_privileges(self):
        payload = {"username": "new", "password1": self.password, "password2": self.password, "accept_terms": "on"}
        self.assertEqual(self.client.post(reverse("register"), payload).status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="new").exists())
        payload["email"] = "new@example.invalid"
        self.assertRedirects(self.client.post(reverse("register"), payload), reverse("account_email"))
        user = get_user_model().objects.get(username="new")
        self.assertEqual(user.email, "")
        self.assertTrue(needs_verification(user))
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertNotContains(self.client.get(reverse("account_email")), 'home/social.js')
        self.assertRedirects(self.client.get(reverse("party_mine")), reverse("account_email"))
        self.assertEqual(len(mail.outbox), 1)

    def test_interrupted_registration_cannot_leave_an_unrestricted_legacy_account(self):
        with patch("home.account_security.AccountSecurity.objects.create", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                create_registered_user(username="interrupted", password=self.password)
        self.assertFalse(get_user_model().objects.filter(username="interrupted").exists())

    def test_legacy_email_rules_remain_but_administrators_must_enrol_two_factor(self):
        admin = get_user_model().objects.create_superuser("admin", "", self.password)
        # An ordinary client has only the password session: unlike the fully
        # authenticated fixtures used by permission tests, it has no OTP proof.
        client = Client()
        for user in (self.user, admin):
            client.force_login(user)
            self.assertFalse(needs_verification(user))
            if user == admin:
                self.assertRedirects(client.get(reverse("party_mine")), reverse("account_email_two_factor_verify"),
                                     fetch_redirect_response=False)
            else:
                self.assertEqual(client.get(reverse("party_mine")).status_code, 200)
                self.assertContains(client.get(reverse("account_email")), "Bekreft e-postadressen for å kunne tilbakestille passordet")
        self.assertFalse(AccountSecurity.objects.exists())

    def test_confirmation_is_one_use_post_csrf_protected_and_does_not_login(self):
        token = self.token()
        url = reverse("account_confirm_email", kwargs={"token": token})
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(url).status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "")
        self.assertEqual(client.post(url).status_code, 403)
        response = client.post(url, {"csrfmiddlewaretoken": client.cookies["csrftoken"].value})
        self.assertRedirects(response, reverse("login"))
        self.assertNotIn("_auth_user_id", client.session)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "private@example.invalid")
        self.assertEqual(client.get(url).status_code, 400)

    def test_expired_and_tampered_tokens_fail_without_changing_address(self):
        token = self.token()
        for bad in (token + "x", "invalid"):
            with self.assertRaises(ValueError):
                verification_row(bad)
        with override_settings(ACCOUNT_CONFIRMATION_MAX_AGE=-1), self.assertRaises(ValueError):
            verification_row(token)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "")

    def test_email_change_preserves_active_address_until_new_confirmation(self):
        confirm_verification(self.token())
        self.user.refresh_from_db()
        self.client.force_login(self.user)
        AccountSecurity.objects.filter(user=self.user).update(verification_sent_at=timezone.now() - timedelta(minutes=2))
        payload = {"email": "changed@example.invalid"}
        self.assertContains(self.client.post(reverse("account_email"), payload), "gjeldende passord")
        payload["current_password"] = self.password
        self.assertRedirects(self.client.post(reverse("account_email"), payload), reverse("account_email"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "private@example.invalid")
        token = re.search(r"/confirm/([^/]+)/", mail.outbox[-1].body).group(1)
        confirm_verification(token)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "changed@example.invalid")

    def test_resend_wait_and_newest_link_invalidate_previous_token(self):
        old = self.token()
        with self.assertRaisesMessage(ValueError, "ett minutt"):
            self.token()
        AccountSecurity.objects.filter(user=self.user).update(verification_sent_at=timezone.now() - timedelta(minutes=2))
        new = self.token()
        with self.assertRaises(ValueError):
            verification_row(old)
        self.assertEqual(verification_row(new).user_id, self.user.pk)

    def test_email_links_use_configured_origin_and_do_not_disclose_address_on_confirmation_page(self):
        send_verification(self.user, "secret@example.invalid")
        body = mail.outbox[0].body
        self.assertIn("http://127.0.0.1:8001/accounts/email/confirm/", body)
        token = re.search(r"/confirm/([^/]+)/", body).group(1)
        response = self.client.get(reverse("account_confirm_email", kwargs={"token": token}))
        self.assertNotContains(response, "secret@example.invalid")

    def test_verification_and_reset_mail_follow_language_and_configured_https_origin(self):
        self.user.email = "verified@example.invalid"
        self.user.save(update_fields=["email"])
        AccountSecurity.objects.create(user=self.user, email_verified_at=timezone.now())
        for language, verification_phrase, reset_phrase in (
                ("nb", "Bekreft e-postadressen ved", "Åpne lenken for å velge et nytt passord:"),
                ("en-gb", "Verify your email address", "Open this link to choose a new password:")):
            with self.subTest(language=language), override_settings(ACCOUNT_SITE_URL="https://envoyatlas.site"):
                client = Client()
                client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                client.force_login(self.user)
                AccountSecurity.objects.filter(user=self.user).update(verification_sent_at=None)
                response = client.post(reverse("account_email"), {"email": "new@example.invalid", "current_password": self.password})
                self.assertEqual(response.status_code, 302)
                self.assertTrue(verification_phrase in mail.outbox[-1].body)
                self.assertTrue("https://envoyatlas.site/accounts/email/confirm/" in mail.outbox[-1].body)
                client.post(reverse("logout"))
                self.assertEqual(client.post(reverse("password_reset"), {"email": self.user.email}).status_code, 302)
                self.assertTrue(reset_phrase in mail.outbox[-1].body)
                self.assertTrue("https://envoyatlas.site/accounts/password/reset/" in mail.outbox[-1].body)

    def test_console_cannot_receive_verification_or_password_reset_bearer_links(self):
        self.user.email = "verified@example.invalid"
        self.user.save(update_fields=["email"])
        AccountSecurity.objects.create(user=self.user, email_verified_at=timezone.now())
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"), patch("sys.stdout") as output:
            with self.assertLogs("home.account_security", level="ERROR"), self.assertRaisesMessage(ValueError, "Meldingen kunne ikke sendes"):
                send_verification(self.user, "new@example.invalid")
            with self.assertLogs("home.account_views", level="ERROR"):
                response = self.client.post(reverse("password_reset"), {"email": self.user.email})
            self.assertEqual(response.status_code, 302)
            output.write.assert_not_called()
        self.assertFalse(len(mail.outbox))

    def test_reset_unknown_unverified_and_verified_share_response_but_only_verified_receives_email(self):
        self.user.email = "legacy@example.invalid"
        self.user.save()
        responses = [self.client.post(reverse("password_reset"), {"email": address})
                     for address in ("missing@example.invalid", self.user.email)]
        self.assertEqual([row.status_code for row in responses], [302, 302])
        self.assertEqual(responses[0].url, responses[1].url)
        self.assertEqual(len(mail.outbox), 0)
        confirm_verification(self.token(address="verified@example.invalid"))
        response = self.client.post(reverse("password_reset"), {"email": "verified@example.invalid"})
        self.assertEqual(response.url, responses[0].url)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("http://127.0.0.1:8001/accounts/password/reset/", mail.outbox[0].body)

    def test_password_reset_is_one_use_and_old_sessions_stop_authenticating(self):
        confirm_verification(self.token())
        self.user.refresh_from_db()
        self.client.force_login(self.user)
        old_session = self.client.session.session_key
        token = default_token_generator.make_token(self.user)
        url = reverse("password_reset_confirm", kwargs={"uidb64": urlsafe_base64_encode(force_bytes(self.user.pk)), "token": token})
        reset = Client()
        follow_url = reset.get(url).url
        self.assertEqual(reset.post(follow_url, {"new_password1": "a-new-long-independent-password!385", "new_password2": "a-new-long-independent-password!385"}).status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("a-new-long-independent-password!385"))
        self.assertFalse(default_token_generator.check_token(self.user, token))
        self.assertEqual(self.client.get(reverse("account")).status_code, 302)

    def test_an_account_without_a_password_gets_its_first_one_by_email(self):
        # Made with Google or Discord. The account pages say «Lag et passord med
        # «Tilbakestill passord»», but until 28 December 2026 no e-mail came.
        self.user.set_unusable_password()
        self.user.save()
        confirm_verification(self.token(address="mine@example.invalid"))
        self.client.post(reverse("password_reset"), {"email": "Mine@example.invalid"})
        self.assertEqual([message.to for message in mail.outbox], [["mine@example.invalid"]])
        path = re.search(r"/accounts/password/reset/\S+", mail.outbox[0].body).group()
        browser, new = Client(), "a-new-long-independent-password!385"
        self.assertEqual(browser.post(browser.get(path).url, {"new_password1": new, "new_password2": new}).status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new))

    def test_reset_never_reaches_a_closed_account_or_a_lookalike_address(self):
        confirm_verification(self.token(address="mike@example.invalid"))
        self.client.post(reverse("password_reset"), {"email": "m\N{LATIN SMALL LETTER DOTLESS I}ke@example.invalid"})
        get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)
        self.client.post(reverse("password_reset"), {"email": "mike@example.invalid"})
        self.assertEqual(mail.outbox, [])

    def test_login_registration_and_email_attempts_are_bounded_without_raw_metadata(self):
        for _ in range(15):
            self.client.post(reverse("login"), {"username": "missing@example.invalid", "password": "wrong"})
        response = self.client.post(reverse("login"), {"username": self.user.username, "password": self.password})
        self.assertContains(response, "For mange innloggingsforsøk")
        self.assertNotIn("_auth_user_id", self.client.session)
        for row in AccountRateLimit.objects.all():
            self.assertNotIn("127.0.0.1", row.key)
            self.assertNotIn("missing", row.key)
        self.assertLess(AccountRateLimit.objects.count(), 6)

    def test_expired_limit_is_removed_and_restarts(self):
        self.assertTrue(consume_limit("test", "value", limit=1, seconds=60))
        self.assertFalse(consume_limit("test", "value", limit=1, seconds=60))
        AccountRateLimit.objects.update(reset_at=timezone.now() - timedelta(seconds=1))
        self.assertTrue(consume_limit("test", "value", limit=1, seconds=60))
        self.assertEqual(AccountRateLimit.objects.count(), 1)

    def test_old_session_chat_and_test_api_stop_immediately_and_data_remains(self):
        self.client.force_login(self.user)
        admin = get_user_model().objects.create_superuser("admin", "", self.password)
        restriction = restrict_account(user=self.user, actor=admin, kind="suspended", reason="Moderering")
        for path in (reverse("contact_action"), "/test-games/", reverse("account")):
            self.client.force_login(self.user)
            response = self.client.post(path, {"action": "request", "user_id": admin.pk})
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("_auth_user_id", self.client.session)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())

    def test_restricted_login_rejected_expiry_automatically_restores_access(self):
        admin = get_user_model().objects.create_superuser("admin", "", self.password)
        row = restrict_account(user=self.user, actor=admin, kind="banned", reason="Pause", expires_at=timezone.now() + timedelta(hours=1))
        response = self.client.post(reverse("login"), {"username": self.user.username, "password": self.password})
        self.assertContains(response, "Kontoen er sperret")
        AccountRestriction.objects.filter(pk=row.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(active_restriction(self.user))
        self.assertRedirects(self.client.post(reverse("login"), {"username": self.user.username, "password": self.password}), reverse("party_mine"))

    def test_admin_cannot_suspend_self_or_last_active_admin(self):
        admin = get_user_model().objects.create_superuser("admin", "", self.password)
        with self.assertRaisesMessage(ValidationError, "egen"):
            restrict_account(user=admin, actor=admin, kind="banned")
        inactive = get_user_model().objects.create_superuser("inactive", "", self.password)
        inactive.is_active = False
        inactive.save()
        with self.assertRaisesMessage(ValidationError, "siste"):
            restrict_account(user=admin, actor=inactive, kind="banned")

    def test_admin_moderation_form_and_own_deactivation_show_validation_error(self):
        admin = get_user_model().objects.create_superuser("admin", "", self.password)
        self.client.force_login(admin)
        url = reverse("admin:home_accountrestriction_add")
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {"user": self.user.pk, "kind": "banned", "reason": "Test"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(AccountRestriction.objects.get(user=self.user).created_by_id, admin.pk)
        response = self.client.post(url, {"user": admin.pk, "kind": "banned", "reason": "Test"})
        self.assertContains(response, "egen administratorkonto")
        response = self.client.post(reverse("admin:auth_user_change", args=[admin.pk]), {
            "username": admin.username, "email": "", "is_staff": "on", "is_superuser": "on",
        })
        self.assertContains(response, "egne administratorrettigheter")
        admin.refresh_from_db()
        self.assertTrue(admin.is_active)

    def test_staff_with_change_user_cannot_take_over_a_superuser_or_grant_admin_flags(self):
        from django.contrib.auth.models import Permission
        admin = get_user_model().objects.create_superuser("admin", "", self.password)
        staff = get_user_model().objects.create_user("staff", password=self.password, is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="change_user"))
        self.client.force_login(staff)
        self.assertEqual(self.client.post(reverse("admin:auth_user_change", args=[admin.pk]), {
            "username": admin.username, "is_active": "on", "is_staff": "on", "is_superuser": "on",
        }).status_code, 403)
        response = self.client.post(reverse("admin:auth_user_change", args=[staff.pk]), {
            "username": staff.username, "email": "", "is_active": "on", "is_superuser": "on",
            "is_staff": "on", "first_name": "Navn",
            "date_joined_0": staff.date_joined.strftime("%Y-%m-%d"),
            "date_joined_1": staff.date_joined.strftime("%H:%M:%S"),
        })
        self.assertEqual(response.status_code, 302)
        staff.refresh_from_db()
        self.assertFalse(staff.is_superuser)
