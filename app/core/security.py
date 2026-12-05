import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta
from functools import lru_cache

import jwt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pwdlib import PasswordHash

from app.core.config import settings
from app.db.base import utcnow

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "paysplit"

_password_hash = PasswordHash.recommended()  # Argon2id
# Verified against when the email is unknown, so response time doesn't reveal accounts.
_DUMMY_HASH = _password_hash.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if password_hash is None:
        _password_hash.verify(password, _DUMMY_HASH)
        return False
    return _password_hash.verify(password, password_hash)


def create_access_token(
    user_id: uuid.UUID, role: str, audience: str, session_family_id: uuid.UUID
) -> str:
    now = utcnow()
    claims = {
        "iss": JWT_ISSUER,
        "sub": str(user_id),
        "aud": audience,
        "role": role,
        "sid": str(session_family_id),
        "type": "access",
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_ttl_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, audience: str | list[str]) -> dict:
    """Raises jwt.ExpiredSignatureError or jwt.InvalidTokenError."""
    claims = jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[JWT_ALGORITHM],
        audience=audience,
        issuer=JWT_ISSUER,
        options={"require": ["exp", "iat", "sub", "aud", "sid", "type"]},
    )
    if claims.get("type") != "access":
        raise jwt.InvalidTokenError("not an access token")
    return claims


def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_email_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_email_code(purpose: str, user_id: uuid.UUID, code: str) -> str:
    message = f"{purpose}:{user_id}:{code}".encode()
    return hmac.new(settings.jwt_secret.encode(), message, hashlib.sha256).hexdigest()


# ---- PII (ID numbers) --------------------------------------------------------

def _derive_key(info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(settings.pii_secret.encode())


@lru_cache
def _pii_fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_derive_key(b"paysplit:pii:encrypt")))


@lru_cache
def _pii_hash_key() -> bytes:
    return _derive_key(b"paysplit:pii:hash")


def encrypt_pii(value: str) -> str:
    return _pii_fernet().encrypt(value.encode()).decode()


def decrypt_pii(token: str) -> str:
    return _pii_fernet().decrypt(token.encode()).decode()


def hash_identifier(kind: str, value: str) -> str:
    return hmac.new(_pii_hash_key(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()
