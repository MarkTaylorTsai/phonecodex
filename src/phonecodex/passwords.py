"""Password hashing for the PhoneCodex proxy.

New hashes use scrypt with a random salt and are stored as::

    scrypt$<n>$<r>$<p>$<salt, base64>$<hash, base64>

Hashes written by PhoneCodex 0.3 and earlier are a bare, unsalted SHA-256 hex
digest. They are still accepted so existing sessions keep working, and
:func:`needs_rehash` tells callers to replace them with a scrypt hash the next
time the plain password is known (the proxy does this after a successful login).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re

SCHEME = "scrypt"
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
HASH_BYTES = 32
# 128 * n * r bytes of memory are needed; refuse parameters (e.g. from an edited
# session file) that would need more than this.
_MAX_SCRYPT_MEMORY = 64 * 1024 * 1024
_LEGACY_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _b64encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=dklen,
        maxmem=_MAX_SCRYPT_MEMORY + 1024 * 1024,
    )


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Return a salted scrypt hash of ``password`` in PhoneCodex's storage format."""

    salt = os.urandom(SALT_BYTES) if salt is None else salt
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, HASH_BYTES)
    return f"{SCHEME}${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64encode(salt)}${_b64encode(digest)}"


def is_legacy_hash(stored: str) -> bool:
    """True for an unsalted SHA-256 hex digest written by PhoneCodex 0.3 or earlier."""

    return bool(_LEGACY_SHA256.fullmatch(stored.strip().lower()))


def needs_rehash(stored: str) -> bool:
    """True when ``stored`` is a hash that should be replaced by a current scrypt hash."""

    if not stored:
        return False
    if is_legacy_hash(stored):
        return True
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != SCHEME:
        return False
    return parts[1:4] != [str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P)]


def verify_password(password: str, stored: str) -> bool:
    """Check ``password`` against a stored hash in either supported format."""

    if not stored:
        return False
    if is_legacy_hash(stored):
        legacy = hashlib.sha256(password.encode("utf-8")).hexdigest()
        return hmac.compare_digest(legacy, stored.strip().lower())

    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != SCHEME:
        return False
    try:
        n, r, p = (int(value) for value in parts[1:4])
        salt = base64.b64decode(parts[4], validate=True)
        expected = base64.b64decode(parts[5], validate=True)
    except (ValueError, binascii.Error):
        return False
    if n < 2 or n & (n - 1) or r < 1 or p < 1 or p > 16 or not expected:
        return False
    if 128 * n * r > _MAX_SCRYPT_MEMORY:
        return False
    try:
        candidate = _scrypt(password, salt, n, r, p, len(expected))
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(candidate, expected)
