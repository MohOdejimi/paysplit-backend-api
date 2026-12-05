import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import decode_access_token
from app.db.base import utcnow
from app.db.models import AuthSession, User, UserStatus
from app.db.session import SessionLocal
from app.providers.brevo import build_email_provider
from app.providers.ports import EmailProvider


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_email_provider: EmailProvider | None = None


def get_email_provider() -> EmailProvider:
    global _email_provider
    if _email_provider is None:
        _email_provider = build_email_provider()
    return _email_provider


DbSession = Annotated[Session, Depends(get_db)]
Email = Annotated[EmailProvider, Depends(get_email_provider)]


@dataclass(frozen=True)
class ClientInfo:
    ip: str | None
    user_agent: str | None


def get_client_info(request: Request) -> ClientInfo:
    ip = request.client.host if request.client else None
    user_agent = (request.headers.get("user-agent") or "")[:255] or None
    return ClientInfo(ip=ip, user_agent=user_agent)


Client = Annotated[ClientInfo, Depends(get_client_info)]


@dataclass(frozen=True)
class AuthContext:
    user: User
    session_family_id: uuid.UUID
    audience: str


_bearer = HTTPBearer(auto_error=False)
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]

_UNAUTHENTICATED = {"WWW-Authenticate": "Bearer"}


def _authenticate(creds: HTTPAuthorizationCredentials | None, db: Session, audiences: list[str]) -> AuthContext:
    if creds is None:
        raise AppError(401, "NOT_AUTHENTICATED", "Missing bearer token.", headers=_UNAUTHENTICATED)
    try:
        claims = decode_access_token(creds.credentials, audiences)
        user_id = uuid.UUID(claims["sub"])
        family_id = uuid.UUID(claims["sid"])
    except jwt.ExpiredSignatureError:
        raise AppError(401, "TOKEN_EXPIRED", "Access token has expired.", headers=_UNAUTHENTICATED)
    except (jwt.InvalidTokenError, ValueError):
        raise AppError(401, "INVALID_TOKEN", "Access token is invalid.", headers=_UNAUTHENTICATED)

    user = db.get(User, user_id)
    session_active = db.scalar(
        select(AuthSession.id)
        .where(
            AuthSession.family_id == family_id,
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > utcnow(),
        )
        .limit(1)
    )
    if user is None or session_active is None:
        raise AppError(401, "INVALID_TOKEN", "Session is no longer valid.", headers=_UNAUTHENTICATED)
    if user.status != UserStatus.ACTIVE:
        raise AppError(403, "ACCOUNT_SUSPENDED", "This account is suspended.")
    return AuthContext(user=user, session_family_id=family_id, audience=claims["aud"])


def get_user_context(db: DbSession, creds: Bearer) -> AuthContext:
    return _authenticate(creds, db, ["user"])


def get_any_context(db: DbSession, creds: Bearer) -> AuthContext:
    return _authenticate(creds, db, ["user", "admin"])


def get_admin_context(db: DbSession, creds: Bearer) -> AuthContext:
    ctx = _authenticate(creds, db, ["admin"])
    if not ctx.user.is_admin:
        raise AppError(403, "FORBIDDEN", "Admin access required.")
    return ctx


def get_current_user(ctx: Annotated[AuthContext, Depends(get_user_context)]) -> User:
    return ctx.user


def require_verified_email(user: Annotated[User, Depends(get_current_user)]) -> User:
    if not user.email_verified:
        raise AppError(403, "EMAIL_NOT_VERIFIED", "Verify your email address to continue.")
    return user


UserCtx = Annotated[AuthContext, Depends(get_user_context)]
AnyCtx = Annotated[AuthContext, Depends(get_any_context)]
AdminCtx = Annotated[AuthContext, Depends(get_admin_context)]
CurrentUser = Annotated[User, Depends(get_current_user)]
VerifiedUser = Annotated[User, Depends(require_verified_email)]
