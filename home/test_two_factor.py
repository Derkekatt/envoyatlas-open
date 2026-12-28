"""Legacy app secret storage and replay protections retained for existing data.

These tests use a real TOTP implementation and isolated test accounts. No live
administrator secret, recovery code or session is created here.
"""
from datetime import datetime, timedelta, timezone as datetime_timezone
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from unittest.mock import patch

import pyotp

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.db import close_old_connections
from django.test import RequestFactory, override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .account_models import AccountRateLimit
from .account_security import restrict_account
from .two_factor_models import AdminSecondFactor
from . import two_factor


class AdminSecondFactorTests(TestCase):
    password = "Separate-administrator-password!4987"

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_superuser("Operator", "", self.password)
        self.player = users.objects.create_user("ordinary", password=self.password)
        self.now = timezone.now().replace(microsecond=0)

    def otp(self, secret, offset=0):
        return pyotp.TOTP(secret).at(self.now + timedelta(seconds=offset))

    def enable(self, user=None):
        target = user or self.admin
        factor, secret, nonce = two_factor.begin_setup(target)
        factor, codes = two_factor.activate(target, nonce, self.otp(secret))
        return factor, secret, codes

    def password_login(self, client=None, user=None, next_url=""):
        return (client or self.client).post(reverse("login"), {
            "username": (user or self.admin).username,
            "password": self.password,
            "next": next_url,
        })

    def fresh_code(self, secret):
        """The code used to activate enrollment cannot authenticate again."""
        return self.otp(secret, 30)

    def test_role_flags_require_two_factor_but_usernames_never_grant_admin_access(self):
        staff = get_user_model().objects.create_user("staff", is_staff=True)
        super_only = get_user_model().objects.create_user("super", is_superuser=True)
        fake = get_user_model().objects.create_user("Site(Admin)")
        for user in (self.admin, staff, super_only):
            self.assertTrue(two_factor.requires_two_factor(user))
        for user in (self.player, fake):
            self.assertFalse(two_factor.requires_two_factor(user))
        self.assertFalse(AdminSecondFactor.objects.exists())








    def test_activation_encrypts_secret_hashes_codes_and_rejects_reused_activation_code(self):
        factor, secret, codes = self.enable()
        factor.refresh_from_db()
        self.assertTrue(factor.enabled_at)
        self.assertGreaterEqual(len(codes), 8)
        self.assertEqual(len(codes), len(set(codes)))
        persisted = json.dumps({field.name: str(getattr(factor, field.name)) for field in factor._meta.fields})
        self.assertNotIn(secret, persisted)
        for code in codes:
            self.assertNotIn(code, persisted)
        with self.assertRaises(ValueError):
            two_factor.verify_factor(self.admin, self.otp(secret))
        self.assertEqual(two_factor.verify_factor(self.admin, self.fresh_code(secret)).pk, factor.pk)
        with self.assertRaises(ValueError):
            two_factor.verify_factor(self.admin, self.fresh_code(secret))

    def test_rfc_6238_sha1_vector_is_accepted_at_the_documented_timestamp(self):
        # RFC 6238 Appendix B: SHA1 secret 12345678901234567890 at t=59
        # yields 94287082, or 287082 when configured for six digits.
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        at_59 = datetime.fromtimestamp(59, datetime_timezone.utc)
        with patch("home.two_factor.pyotp.random_base32", return_value=secret), \
                patch("home.two_factor.timezone.now", return_value=at_59):
            _, generated, nonce = two_factor.begin_setup(self.admin)
            self.assertEqual(generated, secret)
            factor, _ = two_factor.activate(self.admin, nonce, "287082")
            self.assertTrue(factor.enabled_at)
            with self.assertRaises(ValueError):
                two_factor.verify_factor(self.admin, "287082")

    def test_expired_tampered_and_cross_account_pending_enrollments_do_not_activate(self):
        _, secret, nonce = two_factor.begin_setup(self.admin)
        with self.assertRaises(ValueError):
            two_factor.activate(self.admin, nonce + "wrong", self.otp(secret))
        staff = get_user_model().objects.create_user("another-admin", is_staff=True)
        with self.assertRaises(ValueError):
            two_factor.activate(staff, nonce, self.otp(secret))
        with patch("home.two_factor.timezone.now", return_value=self.now + timedelta(minutes=11)):
            with self.assertRaises(ValueError):
                two_factor.activate(self.admin, nonce, self.otp(secret))
        self.assertFalse(AdminSecondFactor.objects.get(user=self.admin).enabled_at)

    def test_restarting_setup_invalidates_the_first_secret_and_nonce(self):
        _, old_secret, old_nonce = two_factor.begin_setup(self.admin)
        _, secret, nonce = two_factor.begin_setup(self.admin)
        self.assertNotEqual(secret, old_secret)
        self.assertNotEqual(nonce, old_nonce)
        with self.assertRaises(ValueError):
            two_factor.activate(self.admin, old_nonce, self.otp(old_secret))
        factor, _ = two_factor.activate(self.admin, nonce, self.otp(secret))
        self.assertTrue(factor.enabled_at)




    def test_recovery_code_is_single_use_and_does_not_disable_totp(self):
        factor, secret, codes = self.enable()
        self.assertEqual(two_factor.verify_factor(self.admin, codes[0]).pk, factor.pk)
        with self.assertRaises(ValueError):
            two_factor.verify_factor(self.admin, codes[0])
        self.assertEqual(two_factor.verify_factor(self.admin, self.fresh_code(secret)).pk, factor.pk)
        factor.refresh_from_db()
        self.assertTrue(factor.enabled_at)
        self.assertEqual(len(factor.recovery_hashes), len(codes) - 1)

    def test_recovery_rotation_invalidates_old_codes_and_other_verified_sessions(self):
        factor, _, old_codes = self.enable()
        first = self.session_request()
        second = self.session_request()
        two_factor.mark_verified(first, factor)
        two_factor.mark_verified(second, factor)
        # Retained app records cannot satisfy the mandatory email factor.
        self.assertFalse(two_factor.verified(first))
        factor, new_codes = two_factor.regenerate_recovery(self.admin, old_codes[0])
        self.assertFalse(two_factor.verified(first))
        self.assertFalse(two_factor.verified(second))
        with self.assertRaises(ValueError):
            two_factor.verify_factor(self.admin, old_codes[1])
        self.assertEqual(two_factor.verify_factor(self.admin, new_codes[0]).pk, factor.pk)

    def session_request(self, user=None):
        request = RequestFactory().get("/accounts/")
        request.user = user or self.admin
        request.session = Client().session
        return request

    def test_verified_proof_does_not_transfer_to_another_user_or_factor_version(self):
        factor, _, _ = self.enable()
        request = self.session_request()
        two_factor.mark_verified(request, factor)
        self.assertFalse(two_factor.verified(request))
        request.user = get_user_model().objects.create_user("other-staff", is_staff=True)
        self.assertFalse(two_factor.verified(request))

    def test_old_or_future_session_timestamps_require_fresh_password_and_factor(self):
        factor, _, _ = self.enable()
        request = self.session_request()
        two_factor.record_password_auth(request)
        two_factor.mark_verified(request, factor)
        self.assertTrue(two_factor.password_recent(request))
        self.assertFalse(two_factor.verified(request))
        with patch("home.two_factor.timezone.now", return_value=self.now + timedelta(minutes=11)):
            self.assertFalse(two_factor.password_recent(request))
            self.assertFalse(two_factor.verified(request))
        with patch("home.two_factor.timezone.now", return_value=self.now + timedelta(hours=13)):
            self.assertFalse(two_factor.verified(request))
        with patch("home.two_factor.timezone.now", return_value=self.now - timedelta(minutes=1)):
            self.assertFalse(two_factor.password_recent(request))
            self.assertFalse(two_factor.verified(request))

    def test_factor_does_not_become_accessible_by_plaintext_database_edit_or_lost_key(self):
        factor, secret, codes = self.enable()
        factor.secret_encrypted = secret
        factor.save(update_fields=["secret_encrypted"])
        with self.assertRaises(ValueError):
            two_factor.verify_factor(self.admin, self.fresh_code(secret))
        self.assertEqual(two_factor.verify_factor(self.admin, codes[0]).pk, factor.pk)

    def test_encrypted_secret_is_bound_to_account_and_key_rotation_supports_explicit_fallback(self):
        factor, secret, codes = self.enable()
        staff = get_user_model().objects.create_user("another-staff", is_staff=True)
        other_factor, _, _ = self.enable(staff)
        other_factor.secret_encrypted = factor.secret_encrypted
        other_factor.last_counter = -1
        other_factor.save(update_fields=["secret_encrypted", "last_counter"])
        with self.assertRaises(ValueError):
            two_factor.verify_factor(staff, self.fresh_code(secret))
        from django.conf import settings
        old_key = settings.SECRET_KEY
        with override_settings(SECRET_KEY="a-separate-fresh-encryption-key-for-testing-only"):
            with self.assertRaises(ValueError):
                two_factor.verify_factor(self.admin, self.fresh_code(secret))
        with override_settings(SECRET_KEY="a-separate-fresh-encryption-key-for-testing-only", SECRET_KEY_FALLBACKS=[old_key]):
            self.assertEqual(two_factor.verify_factor(self.admin, self.fresh_code(secret)).pk, factor.pk)
            self.assertEqual(two_factor.verify_factor(self.admin, codes[0]).pk, factor.pk)
            with self.assertRaises(ValueError):
                two_factor.verify_factor(self.admin, codes[0])

    def test_rejected_totp_formats_and_outside_window_never_authenticate(self):
        _, secret, _ = self.enable()
        for code in ("", "abc123", "1234567", "-12345", self.otp(secret, -120), self.otp(secret, 120)):
            with self.subTest(code=code), self.assertRaises(ValueError):
                two_factor.verify_factor(self.admin, code)







class ConcurrentAdminSecondFactorTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("parallel-admin", "", "A-strong-test-password!815")
        _, self.secret, nonce = two_factor.begin_setup(self.user)
        self.factor, self.codes = two_factor.activate(self.user, nonce, pyotp.TOTP(self.secret).now())

    def race(self, code):
        barrier = Barrier(2)

        def attempt():
            close_old_connections()
            try:
                user = get_user_model().objects.get(pk=self.user.pk)
                barrier.wait(timeout=10)
                try:
                    two_factor.verify_factor(user, code)
                except ValueError:
                    return False
                return True
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: attempt(), range(2)))
        self.assertEqual(sorted(outcomes), [False, True])

    def test_same_totp_cannot_authenticate_two_concurrent_requests(self):
        self.race(pyotp.TOTP(self.secret).at(timezone.now() + timedelta(seconds=30)))

    def test_same_recovery_code_cannot_authenticate_two_concurrent_requests(self):
        self.race(self.codes[0])
        self.factor.refresh_from_db()
        self.assertEqual(len(self.factor.recovery_hashes), len(self.codes) - 1)
