import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError
from app.core.security import decode_access_token
from app.db.base import utcnow
from app.db.models import AuthSession, KycStatus, KycVerification, User, UserStatus
from app.db.session import SessionLocal
from app.providers.email import build_email_provider
from app.providers.payments import PaymentRouter, build_payment_router
from app.providers.ports import EmailProvider
from app.providers.verification import VerificationRouter, build_verification_router


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_email_provider: EmailProvider | None = None


def get_session_factory() -> sessionmaker:
    """For background work that outlives the request's session."""
    return SessionLocal


def get_email_provider() -> EmailProvider:
    global _email_provider
    if _email_provider is None:
        _email_provider = build_email_provider()
    return _email_provider


_verification_router: VerificationRouter | None = None


def get_verification_router() -> VerificationRouter:
    global _verification_router
    if _verification_router is None:
        _verification_router = build_verification_router()
    return _verification_router


_payment_router: PaymentRouter | None = None


def get_payment_router() -> PaymentRouter:
    global _payment_router
    if _payment_router is None:
        _payment_router = build_payment_router()
    return _payment_router


DbSession = Annotated[Session, Depends(get_db)]
Email = Annotated[EmailProvider, Depends(get_email_provider)]
Verifier = Annotated[VerificationRouter, Depends(get_verification_router)]
Payments = Annotated[PaymentRouter, Depends(get_payment_router)]
SessionFactory = Annotated[sessionmaker, Depends(get_session_factory)]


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


def require_kyc_approved(user: Annotated[User, Depends(require_verified_email)], db: DbSession) -> User:
    status = db.scalar(
        select(KycVerification.status)
        .where(KycVerification.user_id == user.id)
        .order_by(KycVerification.created_at.desc())
        .limit(1)
    ) or KycStatus.NOT_STARTED
    if status != KycStatus.APPROVED:
        raise AppError(403, "KYC_REQUIRED", "Verify your identity to continue.", details={"kyc_status": status})
    return user


UserCtx = Annotated[AuthContext, Depends(get_user_context)]
AnyCtx = Annotated[AuthContext, Depends(get_any_context)]
AdminCtx = Annotated[AuthContext, Depends(get_admin_context)]
CurrentUser = Annotated[User, Depends(get_current_user)]
VerifiedUser = Annotated[User, Depends(require_verified_email)]
KycApprovedUser = Annotated[User, Depends(require_kyc_approved)]
