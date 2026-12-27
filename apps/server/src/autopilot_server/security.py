"""Password hashing, tokens and time-based one-time passwords."""

import asyncio
import hashlib
import hmac
import secrets
import time
from uuid import UUID

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MIN_PASSWORD_LENGTH = 12
RECOVERY_CODE_COUNT = 10
TOTP_STEP_SECONDS = 30

_hasher = PasswordHasher()  # Argon2id with the library's RFC 9106 defaults.
# Each hash uses 64 MiB, so limit how many run at once.
_hash_slots = asyncio.Semaphore(4)
# Checked when an account does not exist, so response times do not reveal that.
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


async def hash_password(password: str) -> str:
    async with _hash_slots:
        return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password_hash: str | None, password: str) -> bool:
    def verify() -> bool:
        try:
            return _hasher.verify(password_hash or _DUMMY_HASH, password)
        except (VerificationError, InvalidHashError):
            return False

    async with _hash_slots:
        matches = await asyncio.to_thread(verify)
    return matches and password_hash is not None


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def password_problem(password: str, *personal: str) -> str | None:
    lowered = password.lower()
    if len(set(lowered)) < 5:
        return "Use a password with more variety."
    for word in ("password", "autopilot", *(p.lower() for p in personal if len(p) >= 4)):
        if word in lowered:
            return "Do not include your name, your email address or common words."
    return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def digest(value: str) -> bytes:
    """Hash a high-entropy token for storage. Not suitable for passwords."""
    return hashlib.sha256(value.encode()).digest()


def csrf_token(session_token: str) -> str:
    # Derived from the cookie, which scripts cannot read, so nothing extra is stored.
    return hmac.new(session_token.encode(), b"csrf", hashlib.sha256).hexdigest()


class BrowserMark:
    """Lets a browser prove that an account signed in with it before.

    It gives no access. It only keeps that browser's failed sign-ins apart from those
    of strangers, who could otherwise use up the account's or the address's limit.
    """

    def __init__(self, key: str) -> None:
        self._key = HKDF(SHA256(), 32, salt=None, info=b"browser-mark-v1").derive(key.encode())

    def _sign(self, browser: str, email: str) -> str:
        return hmac.new(self._key, f"{browser}:{email}".encode(), hashlib.sha256).hexdigest()

    def issue(self, email: str, browser: str | None = None) -> str:
        browser = browser or secrets.token_urlsafe(16)
        return f"{browser}.{self._sign(browser, email)}"

    def browser(self, mark: str, email: str) -> str | None:
        """The browser's random name, if the mark is ours and for this account."""
        browser, _, signature = mark.partition(".")
        valid = hmac.compare_digest(signature.encode(), self._sign(browser, email).encode())
        return browser if valid else None


def new_recovery_codes() -> list[str]:
    raw = [pyotp.random_base32(32)[:16].lower() for _ in range(RECOVERY_CODE_COUNT)]
    return ["-".join(code[i : i + 4] for i in range(0, 16, 4)) for code in raw]


def recovery_code_digest(code: str) -> bytes:
    return digest("".join(ch for ch in code.lower() if ch.isalnum()))


class SecretBox:
    """Encrypts MFA secrets. Each value is bound to one user."""

    def __init__(self, key: str) -> None:
        derived = HKDF(SHA256(), 32, salt=None, info=b"mfa-secret-v1").derive(key.encode())
        self._cipher = AESGCM(derived)

    def seal(self, value: str, user_id: UUID) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self._cipher.encrypt(nonce, value.encode(), user_id.bytes)

    def open(self, sealed: bytes, user_id: UUID) -> str:
        try:
            return self._cipher.decrypt(sealed[:12], sealed[12:], user_id.bytes).decode()
        except InvalidTag as error:
            raise RuntimeError(
                "An MFA secret cannot be decrypted. Check APP_SECRET_KEY."
            ) from error


def signing_key(secret: str, purpose: str) -> Ed25519PrivateKey:
    """Derive an Ed25519 key. Different purposes give unrelated keys."""
    seed = HKDF(SHA256(), 32, salt=None, info=purpose.encode()).derive(secret.encode())
    return Ed25519PrivateKey.from_private_bytes(seed)


def key_id(key: Ed25519PublicKey) -> str:
    return hashlib.sha256(key.public_bytes_raw()).hexdigest()[:16]


def matching_totp_step(secret: str, code: str) -> int | None:
    """Return the time step a code belongs to, allowing 30 seconds of clock drift."""
    totp = pyotp.TOTP(secret, interval=TOTP_STEP_SECONDS)
    current = int(time.time()) // TOTP_STEP_SECONDS
    for step in (current, current - 1, current + 1):
        if hmac.compare_digest(totp.at(step * TOTP_STEP_SECONDS), code):
            return step
    return None


def totp_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="AI Lab Autopilot")
