"""Administrator email factors with isolated accounts and an in-memory mailbox.

Only delivery readiness is mocked: production must reject console/file/locmem.
Players remain password only, including accounts with legacy optional records.
"""
import json
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

import pyotp
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail, signing
from django.db import OperationalError, close_old_connections
from django.test import RequestFactory, override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from . import email_factor, two_factor
from .account_models import AccountRateLimit, AccountRestriction, AccountSecurity
from .account_security import EMAIL_SALT, confirm_verification, prepare_verification, send_verification
from .email_factor_models import EmailSecondFactor, EmailSecondFactorChallenge
from .support_models import SupportCase, SupportReply
from .support_service import create_case


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_TWO_FACTOR_ENABLED=True, EMAIL_EXTERNAL_DELIVERY=True)
class EmailSecondFactorTests(TestCase):
    password = "Administrator-email-password-5361!"

    def setUp(self):
        self.user = get_user_model().objects.create_superuser("administrator", "admin@example.invalid", self.password)
        AccountSecurity.objects.create(user=self.user, email_verified_at=timezone.now())
        delivery = patch("home.email_factor.delivery_ready", return_value=True)
        delivery.start()
        self.addCleanup(delivery.stop)
        self.delivery_patch = delivery

    def clear_cooldown(self):
        EmailSecondFactor.objects.filter(user=self.user).update(last_sent_at=timezone.now() - timedelta(seconds=61))

    def last_code(self):
        return re.search(r"engangskode er: (\d{6})", mail.outbox[-1].body).group(1)

    def issue(self, purpose="login", nonce=None):
        nonce = nonce or secrets.token_urlsafe(32)
        challenge_id = email_factor.issue_challenge(self.user, nonce, purpose)
        return nonce, challenge_id, self.last_code()

    def enable(self):
        nonce, challenge_id, code = self.issue()
        return email_factor.consume_challenge(self.user, nonce, challenge_id, code, "login")

    def login(self, client=None, user=None, password=None, next_url=""):
        return (client or self.client).post(reverse("login"), {"username": (user or self.user).username,
            "password": password or self.password, "next": next_url})

    def http_verify(self):
        self.login()
        self.clear_cooldown()
        self.assertContains(self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"}), "Koden er sendt")
        self.assertEqual(self.client.post(reverse("account_email_two_factor_verify"), {"action": "confirm", "code": self.last_code()}).status_code, 302)

    def test_players_use_password_only_even_with_legacy_enabled_factor_and_cannot_enable_it(self):
        player = get_user_model().objects.create_user("player", password=self.password)
        EmailSecondFactor.objects.create(user=player, enabled_at=timezone.now())
        self.assertRedirects(self.login(user=player), reverse("party_mine"))
        self.assertFalse(email_factor.requires_email_factor(player))
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)
        for route in ("account_email_two_factor", "account_email_two_factor_verify", "account_two_factor",
                      "account_two_factor_verify", "account_two_factor_recovery"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route)).status_code, 403)
                self.assertEqual(self.client.post(reverse(route), {"action": "send"}).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(EmailSecondFactorChallenge.objects.exists())

    def test_roles_require_email_without_opt_in_but_names_grant_nothing(self):
        for flag in ("is_staff", "is_superuser"):
            user = get_user_model().objects.create_user("role-" + flag, **{flag: True})
            self.assertTrue(email_factor.requires_email_factor(user))
        fake = get_user_model().objects.create_user("Site(Admin)")
        self.assertFalse(email_factor.requires_email_factor(fake))
        self.assertTrue(email_factor.requires_email_factor(self.user))
        self.assertFalse(EmailSecondFactor.objects.exists())

    def test_readiness_requires_real_delivery_and_feature_flags(self):
        self.delivery_patch.stop()
        for backend in ("console", "filebased", "locmem", "dummy"):
            with self.subTest(backend=backend), override_settings(EMAIL_BACKEND=f"django.core.mail.backends.{backend}.EmailBackend"):
                self.assertFalse(email_factor.delivery_ready())
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST="smtp.example.invalid",
                EMAIL_HOST_USER="support@example.invalid", EMAIL_HOST_PASSWORD="smtp-fixture-only",
                EMAIL_PORT=587, EMAIL_USE_TLS=True, EMAIL_USE_SSL=False):
            self.assertTrue(email_factor.delivery_ready())
            with override_settings(EMAIL_TWO_FACTOR_ENABLED=False):
                self.assertFalse(email_factor.delivery_ready())
            with override_settings(EMAIL_EXTERNAL_DELIVERY=False):
                self.assertFalse(email_factor.delivery_ready())

    def test_console_never_receives_a_login_code(self):
        self.delivery_patch.stop()
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"), patch("sys.stdout") as output:
            with self.assertRaisesMessage(ValueError, "E-postkoder kan ikke sendes nå"):
                self.issue()
        output.write.assert_not_called()
        self.assertFalse(EmailSecondFactorChallenge.objects.exists())

    def test_only_confirmed_active_email_receives_codes_not_pending_address(self):
        AccountSecurity.objects.filter(user=self.user).update(pending_email="pending@example.invalid")
        self.issue()
        self.assertEqual(mail.outbox[-1].to, [self.user.email])
        self.clear_cooldown()
        AccountSecurity.objects.filter(user=self.user).update(email_verified_at=None)
        with self.assertRaisesMessage(ValueError, "Bekreft"):
            self.issue()
        self.assertEqual(len(mail.outbox), 1)

    def test_enable_and_disable_purposes_are_rejected(self):
        for purpose in ("enable", "disable"):
            with self.subTest(purpose=purpose), self.assertRaises(ValueError):
                self.issue(purpose)
        self.assertFalse(EmailSecondFactorChallenge.objects.exists())

    def test_code_is_hashed_five_minutes_session_bound_and_single_use(self):
        nonce, challenge_id, code = self.issue()
        row = EmailSecondFactorChallenge.objects.get(pk=challenge_id)
        self.assertNotIn(code, row.code_digest)
        self.assertNotEqual(nonce, row.session_digest)
        self.assertEqual(row.expires_at - row.sent_at, timedelta(minutes=5))
        for other_nonce, purpose in ((secrets.token_urlsafe(32), "login"), (nonce, "reauth")):
            with self.assertRaises(ValueError):
                email_factor.consume_challenge(self.user, other_nonce, challenge_id, code, purpose)
        self.assertTrue(email_factor.consume_challenge(self.user, nonce, challenge_id, code, "login").enabled_at)
        with self.assertRaises(ValueError):
            email_factor.consume_challenge(self.user, nonce, challenge_id, code, "login")

    def test_expired_or_future_codes_never_unlock(self):
        nonce, challenge_id, code = self.issue()
        for values in ({"expires_at": timezone.now() - timedelta(seconds=1)},
                       {"sent_at": timezone.now() + timedelta(minutes=1), "expires_at": timezone.now() + timedelta(minutes=6)}):
            EmailSecondFactorChallenge.objects.filter(pk=challenge_id).update(**values)
            with self.assertRaises(ValueError):
                email_factor.consume_challenge(self.user, nonce, challenge_id, code, "login")
        self.assertTrue(email_factor.requires_email_factor(self.user))
        self.assertFalse(EmailSecondFactor.objects.get(user=self.user).enabled_at)

    def test_five_wrong_guesses_persist_and_lock_even_the_correct_code(self):
        nonce, challenge_id, code = self.issue()
        wrong = "000000" if code != "000000" else "999999"
        for _ in range(5):
            with self.assertRaises(ValueError):
                email_factor.consume_challenge(self.user, nonce, challenge_id, wrong, "login")
        row = EmailSecondFactorChallenge.objects.get(pk=challenge_id)
        self.assertEqual(row.attempts, 5)
        self.assertIsNotNone(row.used_at)
        with self.assertRaises(ValueError):
            email_factor.consume_challenge(self.user, nonce, challenge_id, code, "login")

    def test_resend_waits_one_minute_invalidates_old_attempt_not_other_browser(self):
        nonce, first_id, first_code = self.issue()
        with self.assertRaisesMessage(ValueError, "ett minutt"):
            self.issue(nonce=nonce)
        self.clear_cooldown()
        _, second_id, second_code = self.issue(nonce=nonce)
        with self.assertRaises(ValueError):
            email_factor.consume_challenge(self.user, nonce, first_id, first_code, "login")
        self.clear_cooldown()
        other_nonce, other_id, other_code = self.issue()
        self.assertIsNone(EmailSecondFactorChallenge.objects.get(pk=second_id).used_at)
        email_factor.consume_challenge(self.user, other_nonce, other_id, other_code, "login")
        with self.assertRaises(ValueError):
            email_factor.consume_challenge(self.user, nonce, second_id, second_code, "login")

    def test_send_failure_invalidates_code_and_sanitizes_logs(self):
        with patch("home.site_email.send_system_mail", side_effect=RuntimeError("sensitive delivery detail")):
            with self.assertLogs("home.email_factor", level="ERROR") as logged:
                with self.assertRaisesMessage(ValueError, "Tilgangen forblir sperret"):
                    self.issue()
        self.assertNotIn("sensitive delivery detail", " ".join(logged.output))
        self.assertIsNotNone(EmailSecondFactorChallenge.objects.get().used_at)
        self.assertTrue(email_factor.requires_email_factor(self.user))

    def test_http_send_failure_never_completes_pending_login_or_enables_factor(self):
        self.login()
        with patch("home.site_email.send_system_mail", side_effect=RuntimeError("private SMTP detail")):
            with self.assertLogs("home.email_factor", level="ERROR") as logged:
                response = self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"})
        self.assertContains(response, "Tilgangen forblir sperret")
        self.assertNotContains(response, "private SMTP detail")
        self.assertNotIn("private SMTP detail", " ".join(logged.output))
        self.assertNotIn("email_2fa_proof", self.client.session)
        self.assertIsNone(EmailSecondFactor.objects.get(user=self.user).enabled_at)
        self.assertIsNotNone(EmailSecondFactorChallenge.objects.get(user=self.user).used_at)
        self.assertRedirects(self.client.get(reverse("admin:index")), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)

    def test_login_code_mail_and_errors_follow_manual_language_choice(self):
        for language, phrase in (("nb", "Din engangskode er:"), ("en-gb", "Your one-time code is:")):
            with self.subTest(language=language):
                client = Client()
                client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                self.clear_cooldown()
                self.login(client=client)
                response = client.post(reverse("account_email_two_factor_verify"), {"action": "send"})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(phrase in mail.outbox[-1].body)
                self.assertEqual(mail.outbox[-1].to, [self.user.email])
                self.assertNotIn("email_2fa_proof", client.session)
                error = client.post(reverse("account_email_two_factor_verify"), {"action": "confirm", "code": "wrong"})
                self.assertEqual(error.status_code, 200)
                self.assertEqual(error.headers["Content-Language"], language)
                self.assertNotIn("email_2fa_proof", client.session)

    def test_email_factor_activation_preserves_existing_app_and_recovery_records(self):
        _, secret, nonce = two_factor.begin_setup(self.user)
        app, _ = two_factor.activate(self.user, nonce, pyotp.TOTP(secret).now())
        frozen = (app.secret_encrypted, list(app.recovery_hashes), app.enabled_at, app.last_counter, app.version)
        self.http_verify()
        app.refresh_from_db()
        self.assertTrue((app.secret_encrypted, list(app.recovery_hashes), app.enabled_at, app.last_counter, app.version) == frozen)
        self.assertTrue(EmailSecondFactor.objects.get(user=self.user).enabled_at)
        self.assertIn("email_2fa_proof", self.client.session)

    def test_password_or_active_email_change_invalidates_issued_code(self):
        nonce, challenge_id, code = self.issue()
        self.user.set_password("A-different-password-1794!")
        self.user.save(update_fields=["password"])
        with self.assertRaises(ValueError):
            email_factor.consume_challenge(self.user, nonce, challenge_id, code, "login")
        self.clear_cooldown()
        nonce, challenge_id, code = self.issue()
        self.user.email = "new@example.invalid"
        self.user.save(update_fields=["email"])
        with self.assertRaises(ValueError):
            email_factor.consume_challenge(self.user, nonce, challenge_id, code, "login")

    def test_password_login_is_gated_no_email_on_get_then_real_code_unlocks(self):
        self.assertRedirects(self.login(), reverse("account_email_two_factor_verify"))
        self.assertRedirects(self.client.get(reverse("account")), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
        response = self.client.get(reverse("account"), HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertTrue(response.json()["two_factor_required"])
        self.assertEqual(len(mail.outbox), 0)
        response = self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"})
        self.assertContains(response, "Koden er sendt")
        code = self.last_code()
        self.assertNotContains(response, code)
        self.assertNotIn(code, json.dumps(dict(self.client.session)))
        self.assertRedirects(self.client.post(reverse("account_email_two_factor_verify"), {"action": "confirm", "code": code}), reverse("party_mine"))
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)

    def test_old_app_proof_and_recovery_codes_cannot_unlock_or_authorize_address_change(self):
        _, secret, nonce = two_factor.begin_setup(self.user)
        app, recovery = two_factor.activate(self.user, nonce, pyotp.TOTP(secret).now())
        self.client.force_login(self.user)
        request = RequestFactory().get("/")
        request.user, request.session = self.user, self.client.session
        two_factor.mark_verified(request, app)
        request.session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        self.assertFalse(two_factor.verified(request))
        for path in (reverse("admin:index"), reverse("moderation_dashboard"), reverse("party_mine"), "/workshop/"):
            with self.subTest(path=path):
                self.assertRedirects(self.client.get(path), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
        with self.assertRaises(ValueError):
            prepare_verification(self.user, "attacker@example.invalid", second_factor_proof=request.session["admin_2fa_proof"])
        self.assertEqual(self.client.post(reverse("account_email_two_factor_verify"), {"action": "confirm", "code": recovery[0]}).status_code, 200)
        self.assertNotIn("email_2fa_proof", self.client.session)

    def test_django_admin_password_login_cannot_bypass_email(self):
        response = self.client.post(reverse("admin:login"), {"username": self.user.username,
            "password": self.password, "next": reverse("admin:index")})
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(self.client.get(reverse("admin:index")), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)

    def test_old_password_only_session_must_reconfirm_password_to_send(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"}), "Gjeldende passord stemmer ikke")
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(self.client.post(reverse("account_email_two_factor_verify"), {"action": "send", "current_password": self.password}), "Koden er sendt")

    def test_another_browser_cannot_use_same_code(self):
        self.login()
        self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"})
        code = self.last_code()
        other = Client()
        self.login(other)
        self.assertContains(other.post(reverse("account_email_two_factor_verify"), {"action": "confirm", "code": code}), "Koden er feil")
        self.assertNotIn("email_2fa_proof", other.session)

    def test_csrf_required_and_missing_mail_delivery_keeps_admin_locked(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.user)
        for route in ("account_email_two_factor", "account_email_two_factor_verify"):
            self.assertEqual(browser.post(reverse(route), {"action": "send", "current_password": self.password}).status_code, 403)
        self.login()
        self.delivery_patch.stop()
        self.assertContains(self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"}), "E-postkoder kan ikke sendes nå")
        self.assertNotIn("email_2fa_proof", self.client.session)
        self.assertRedirects(self.client.get(reverse("admin:index")), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)

    def test_sending_is_rate_limited_despite_advancing_resend_cooldown(self):
        self.login()
        for _ in range(5):
            self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"})
            self.clear_cooldown()
        self.assertContains(self.client.post(reverse("account_email_two_factor_verify"), {"action": "send"}), "For mange utsendinger")
        self.assertEqual(len(mail.outbox), 5)
        self.assertTrue(AccountRateLimit.objects.exists())

    def test_admin_has_no_disable_actions(self):
        self.http_verify()
        factor = EmailSecondFactor.objects.get(user=self.user)
        version = factor.version
        for action in ("begin_disable", "confirm_disable", "begin_enable", "confirm_enable"):
            self.client.post(reverse("account_email_two_factor"), {"action": action, "current_password": self.password})
        factor.refresh_from_db()
        self.assertTrue(factor.enabled_at)
        self.assertEqual(factor.version, version)

    def test_password_reset_preserves_factor_and_requires_new_email_code(self):
        _, app_secret, app_nonce = two_factor.begin_setup(self.user)
        app, _ = two_factor.activate(self.user, app_nonce, pyotp.TOTP(app_secret).now())
        app_frozen = (app.secret_encrypted, list(app.recovery_hashes), app.enabled_at, app.last_counter)
        self.enable()
        token = default_token_generator.make_token(self.user)
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        browser = Client()
        response = browser.get(reverse("password_reset_confirm", args=[uid, token]))
        response = browser.post(response.url, {"new_password1": "Reset-password-still-needs-code-893!", "new_password2": "Reset-password-still-needs-code-893!"})
        self.assertRedirects(response, reverse("password_reset_complete"))
        self.assertRedirects(self.login(password="Reset-password-still-needs-code-893!"), reverse("account_email_two_factor_verify"))
        app.refresh_from_db()
        self.assertTrue((app.secret_encrypted, list(app.recovery_hashes), app.enabled_at, app.last_counter) == app_frozen)

    def test_address_change_requires_fresh_email_proof_and_revokes_old_sessions(self):
        _, app_secret, app_nonce = two_factor.begin_setup(self.user)
        app, _ = two_factor.activate(self.user, app_nonce, pyotp.TOTP(app_secret).now())
        app_frozen = (app.secret_encrypted, list(app.recovery_hashes), app.enabled_at, app.last_counter)
        self.http_verify()
        proof = dict(self.client.session["email_2fa_proof"])
        with self.assertRaisesMessage(ValueError, "Bekreft identiteten"):
            prepare_verification(self.user, "new@example.invalid")
        with self.assertRaisesMessage(ValueError, "Bekreft identiteten"):
            prepare_verification(self.user, "new@example.invalid", second_factor_proof={**proof, "at": timezone.now().timestamp() - 601})
        old_version = EmailSecondFactor.objects.get(user=self.user).version
        _, token = prepare_verification(self.user, "new@example.invalid", second_factor_proof=proof)
        self.assertEqual(confirm_verification(token).email, "new@example.invalid")
        self.assertNotEqual(EmailSecondFactor.objects.get(user=self.user).version, old_version)
        app.refresh_from_db()
        self.assertTrue((app.secret_encrypted, list(app.recovery_hashes), app.enabled_at, app.last_counter) == app_frozen)
        self.assertRedirects(self.client.get(reverse("account")), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)

    def test_password_change_invalidates_address_change_link(self):
        self.http_verify()
        _, token = prepare_verification(self.user, "new@example.invalid", second_factor_proof=self.client.session["email_2fa_proof"])
        self.user.set_password("Changed-after-address-consent-275!")
        self.user.save(update_fields=["password"])
        with self.assertRaisesMessage(ValueError, "ny identitetsbekreftelse"):
            confirm_verification(token)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin@example.invalid")

    def test_reauthentication_for_address_change_requires_password_and_fresh_code(self):
        self.http_verify()
        session = self.client.session
        session["email_2fa_proof"] = {**session["email_2fa_proof"], "at": timezone.now().timestamp() - 601}
        session.save()
        self.assertContains(self.client.post(reverse("account_email"), {"email": "new@example.invalid", "current_password": self.password}), "Bekreft identiteten")
        target = reverse("account_email_two_factor_verify") + "?purpose=reauth"
        self.clear_cooldown()
        self.assertContains(self.client.post(target, {"action": "send", "current_password": self.password}), "Koden er sendt")
        self.assertRedirects(self.client.post(target, {"action": "confirm", "code": self.last_code()}), reverse("account_email"))
        self.assertRedirects(self.client.post(reverse("account_email"), {"email": "new@example.invalid", "current_password": self.password}), reverse("account_email"))

    def test_stale_user_password_snapshot_cannot_send_code(self):
        current = get_user_model().objects.get(pk=self.user.pk)
        current.set_password("Concurrent-password-change-437!")
        current.save(update_fields=["password"])
        with self.assertRaisesMessage(ValueError, "Passordet er endret"):
            self.issue()
        self.assertFalse(EmailSecondFactorChallenge.objects.exists())

    def test_proofs_bind_identity_password_email_version_and_clock(self):
        factor = self.enable()
        request = RequestFactory().get("/")
        request.user, request.session = self.user, Client().session
        email_factor.mark_verified(request, factor)
        self.assertTrue(email_factor.verified(request))
        original = dict(request.session["email_2fa_proof"])
        for marker in ({**original, "uid": "9999"}, {**original, "hash": "wrong"}, {**original, "email": "other@example.invalid"},
                       {**original, "version": "wrong"}, {**original, "at": timezone.now().timestamp() - 13 * 3600},
                       {**original, "at": timezone.now().timestamp() + 60}):
            request.session["email_2fa_proof"] = marker
            self.assertFalse(email_factor.verified(request))

    def test_private_support_and_api_are_gated_before_code(self):
        case, _ = create_case(self.user, subject="PRIVATE-SUPPORT-SUBJECT", category="account",
            message="PRIVATE-SUPPORT-MESSAGE", contact_email="private-support@example.invalid")
        SupportReply.objects.create(case=case, body="PRIVATE-SUPPORT-REPLY")
        self.login()
        for url in (reverse("support_home"), reverse("support_case", args=[case.pk])):
            response = self.client.get(url)
            self.assertRedirects(response, reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
            for private in (case.subject, case.message, case.contact_email, "PRIVATE-SUPPORT-REPLY"):
                self.assertNotContains(response, private, status_code=302)
        self.assertEqual(self.client.post(reverse("support_case", args=[case.pk]), {"body": "unauthorized reply"}).status_code, 302)
        self.assertEqual(case.replies.count(), 1)
        self.assertEqual(self.client.get(reverse("support_home"), HTTP_ACCEPT="application/json").status_code, 403)

    def test_restricted_admin_has_guest_support_but_no_private_case(self):
        case, _ = create_case(self.user, subject="PRIVATE-RESTRICTED-SUBJECT", category="appeal",
            message="PRIVATE-RESTRICTED-MESSAGE", contact_email="private-restricted@example.invalid")
        self.login()
        AccountRestriction.objects.create(user=self.user, kind="suspended", reason="Appeal allowed")
        response = self.client.get(reverse("support_home"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, case.subject)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("support_case", args=[case.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("support_home"), {"subject": "Guest appeal", "category": "appeal",
            "message": "Please review restriction", "email": "guest@example.invalid", "website": ""}).status_code, 302)
        self.assertIsNone(SupportCase.objects.get(subject="Guest appeal").user_id)

    @override_settings(DEBUG=True)
    def test_busy_database_never_echoes_code_or_sql(self):
        self.login()
        with patch("home.email_factor_views.email_factor.consume_challenge", side_effect=OperationalError("private SQL detail")):
            response = self.client.post(reverse("account_email_two_factor_verify"), {"action": "confirm", "code": "456789"})
        self.assertEqual(response.status_code, 409)
        self.assertNotContains(response, "private SQL", status_code=409)
        self.assertNotContains(response, "456789", status_code=409)
        self.assertIn("no-store", response["Cache-Control"])


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_TWO_FACTOR_ENABLED=True, EMAIL_EXTERNAL_DELIVERY=True)
class InitialAdminEmailTests(TestCase):
    password = "Initial-administrator-password-7126!"

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("initial-admin", "", self.password)
        AccountSecurity.objects.create(user=self.admin, pending_email="pending@example.invalid")
        delivery = patch("home.email_factor.delivery_ready", return_value=True)
        delivery.start()
        self.addCleanup(delivery.stop)
        self.delivery_patch = delivery

    def password_proof(self, user=None):
        request = RequestFactory().get("/")
        request.user, request.session = user or self.admin, Client().session
        email_factor.record_password_auth(request)
        return request.session["email_2fa_password"]

    def prepare(self):
        return prepare_verification(self.admin, "confirmed@example.invalid", bootstrap_password_proof=self.password_proof())

    def test_current_password_bootstraps_email_without_app_but_still_requires_login_code(self):
        self.client.post(reverse("login"), {"username": self.admin.username, "password": self.password})
        self.assertEqual(self.client.get(reverse("account_email")).status_code, 200)
        response = self.client.post(reverse("account_email"), {"email": "confirmed@example.invalid", "current_password": self.password})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(mail.outbox[-1].to, ["confirmed@example.invalid"])
        token = re.search(r"/accounts/email/confirm/([^\s/]+)/", mail.outbox[-1].body).group(1)
        self.assertEqual(self.client.get(reverse("account_confirm_email", args=[token])).status_code, 200)
        self.assertEqual(self.client.post(reverse("account_confirm_email", args=[token])).status_code, 302)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.email, "confirmed@example.invalid")
        self.assertNotIn("email_2fa_proof", self.client.session)
        self.assertRedirects(self.client.get(reverse("account")), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)

    def test_bootstrap_proof_requires_current_password_user_and_recent_time(self):
        proofs = [None, {}, {**self.password_proof(), "hash": "wrong"}, {**self.password_proof(), "at": timezone.now().timestamp() - 601}]
        other = get_user_model().objects.create_superuser("other", "", self.password)
        proofs.append(self.password_proof(other))
        for proof in proofs:
            with self.subTest(proof=proof), self.assertRaises(ValueError):
                prepare_verification(self.admin, "attacker@example.invalid", bootstrap_password_proof=proof)
        self.assertFalse(AccountSecurity.objects.get(user=self.admin).verification_nonce)

    def test_password_change_invalidates_initial_link_and_new_link_is_one_use(self):
        _, token = self.prepare()
        self.admin.set_password("Password-changed-before-confirmation!218")
        self.admin.save(update_fields=["password"])
        with self.assertRaises(ValueError):
            confirm_verification(token)
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.email)
        AccountSecurity.objects.filter(user=self.admin).update(verification_sent_at=timezone.now() - timedelta(seconds=61))
        _, token = self.prepare()
        self.assertEqual(confirm_verification(token).email, "confirmed@example.invalid")
        with self.assertRaises(ValueError):
            confirm_verification(token)

    def test_old_pending_link_without_password_guard_cannot_confirm_admin_email(self):
        row = AccountSecurity.objects.get(user=self.admin)
        row.verification_nonce = secrets.token_urlsafe(32)
        row.save(update_fields=["verification_nonce"])
        token = signing.dumps({"uid": self.admin.pk, "nonce": row.verification_nonce}, salt=EMAIL_SALT)
        with self.assertRaises(ValueError):
            confirm_verification(token)
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.email)

    def test_console_does_not_print_initial_admin_verification_link(self):
        self.delivery_patch.stop()
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"), patch("sys.stdout") as output:
            with self.assertRaises(ValueError):
                send_verification(self.admin, "confirmed@example.invalid", bootstrap_password_proof=self.password_proof())
        output.write.assert_not_called()
        self.assertFalse(AccountSecurity.objects.get(user=self.admin).verification_nonce)

    def test_confirmed_admin_address_cannot_be_replaced_by_password_only_bootstrap(self):
        _, token = self.prepare()
        confirm_verification(token)
        self.admin.refresh_from_db()
        AccountSecurity.objects.filter(user=self.admin).update(verification_sent_at=timezone.now() - timedelta(seconds=61))
        with self.assertRaises(ValueError):
            prepare_verification(self.admin, "attacker@example.invalid", bootstrap_password_proof=self.password_proof())
        self.assertEqual(AccountSecurity.objects.get(user=self.admin).pending_email, "")

    def test_initial_email_post_needs_csrf_and_never_reflects_wrong_password(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.admin)
        self.assertEqual(browser.post(reverse("account_email"), {"email": "confirmed@example.invalid", "current_password": self.password}).status_code, 403)
        self.client.post(reverse("login"), {"username": self.admin.username, "password": self.password})
        response = self.client.post(reverse("account_email"), {"email": "confirmed@example.invalid", "current_password": "WRONG-PRIVATE-PASSWORD"})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "WRONG-PRIVATE-PASSWORD")
        self.assertEqual(len(mail.outbox), 0)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ConcurrentEmailCodeTests(TransactionTestCase):
    def test_simultaneous_code_use_has_exactly_one_winner(self):
        user = get_user_model().objects.create_superuser("parallel", "parallel@example.invalid", "Parallel-admin-password!831")
        AccountSecurity.objects.create(user=user, email_verified_at=timezone.now())
        nonce = secrets.token_urlsafe(32)
        with patch("home.email_factor.delivery_ready", return_value=True):
            challenge_id = email_factor.issue_challenge(user, nonce, "login")
        code = re.search(r"engangskode er: (\d{6})", mail.outbox[-1].body).group(1)
        barrier = Barrier(2)

        def consume():
            close_old_connections()
            try:
                current = get_user_model().objects.get(pk=user.pk)
                barrier.wait(timeout=10)
                email_factor.consume_challenge(current, nonce, challenge_id, code, "login")
                return True
            except ValueError:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(lambda _: consume(), range(2))), [False, True])
