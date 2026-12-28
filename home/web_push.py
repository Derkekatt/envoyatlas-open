"""Web Push without extra packages: RFC 8291 encryption and RFC 8292 (VAPID).

The browser's push service (Google, Mozilla, Apple or Microsoft) only passes
the message on. It is encrypted for that one browser, so the push service
cannot read it.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings

RECORD_SIZE = 4096
ALLOWED_PUSH_HOSTS = (
    # The push services of the browsers people use; never an arbitrary URL.
    "fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com",
    "notify.windows.com", "push.services.mozilla.com",
)


class PushError(Exception):
    pass


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text):
    text = str(text).strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hmac(key, data):
    signer = hmac.HMAC(key, hashes.SHA256())
    signer.update(data)
    return signer.finalize()


def public_bytes(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint) \
        if isinstance(key, ec.EllipticCurvePrivateKey) else \
        key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def private_key_from_b64(text):
    return ec.derive_private_key(int.from_bytes(b64url_decode(text), "big"), ec.SECP256R1())


def generate_vapid_keys():
    """New key pair as (private, public), base64url like the browsers expect."""
    key = ec.generate_private_key(ec.SECP256R1())
    return b64url(key.private_numbers().private_value.to_bytes(32, "big")), b64url(public_bytes(key))


def allowed_endpoint(endpoint):
    parts = urllib.parse.urlsplit(endpoint or "")
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and not parts.username and not parts.password and parts.port in {None, 443}
            and any(host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_PUSH_HOSTS))


def encrypt(payload, p256dh, auth, *, salt=None, server_key=None):
    """RFC 8291 "aes128gcm" body for one subscription."""
    receiver_public = b64url_decode(p256dh)
    auth_secret = b64url_decode(auth)
    if len(receiver_public) != 65 or receiver_public[0] != 4 or len(auth_secret) != 16:
        raise PushError("invalid subscription keys")
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver_public)
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    server_public = public_bytes(server_key)
    salt = salt or os.urandom(16)
    shared = server_key.exchange(ec.ECDH(), receiver)
    # HKDF with the auth secret, then the content key and nonce (RFC 8291 §3.4).
    prk_key = _hmac(auth_secret, shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + receiver_public + server_public + b"\x01")
    prk = _hmac(salt, ikm)
    key = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    if len(payload) + 1 + 16 > RECORD_SIZE:
        raise PushError("payload too large")
    cipher = AESGCM(key).encrypt(nonce, payload + b"\x02", None)
    return salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(server_public)]) + server_public + cipher


def vapid_authorization(endpoint, *, now=None, private_key=None, public_key=None, subject=None):
    """Authorization header that tells the push service who is sending."""
    private_key = private_key or settings.WEBPUSH_PRIVATE_KEY
    public_key = public_key or settings.WEBPUSH_PUBLIC_KEY
    parts = urllib.parse.urlsplit(endpoint)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(now or time.time()) + 12 * 3600,
              "sub": subject or getattr(settings, "WEBPUSH_SUBJECT", "mailto:support@envoyatlas.site")}
    signing_input = (b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode()) + "." +
                     b64url(json.dumps(claims, separators=(",", ":")).encode()))
    der = private_key_from_b64(private_key).sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    token = signing_input + "." + b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={token}, k={public_key}"


def enabled():
    return bool(getattr(settings, "WEBPUSH_PUBLIC_KEY", "") and getattr(settings, "WEBPUSH_PRIVATE_KEY", ""))


def send(endpoint, p256dh, auth, message, *, ttl=86400, timeout=10, opener=None):
    """Send one message; returns the push service's status code.

    201 is delivered to the push service. 404 and 410 mean the browser has
    withdrawn the permission, so the subscription should be deleted.
    """
    if not enabled():
        raise PushError("push is not configured")
    if not allowed_endpoint(endpoint):
        raise PushError("unknown push service")
    body = encrypt(json.dumps(message, ensure_ascii=False).encode("utf-8"), p256dh, auth)
    request = urllib.request.Request(endpoint, data=body, method="POST", headers={
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "TTL": str(ttl), "Urgency": "normal", "Authorization": vapid_authorization(endpoint)})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (OSError, ValueError) as error:
        raise PushError("push service unreachable") from error
