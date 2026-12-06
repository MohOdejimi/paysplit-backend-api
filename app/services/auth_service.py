import hmac
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import ClientInfo
from app.core.errors import AppError
from app.core.security import (
    create_access_token,
    hash_email_code,
    hash_password,
    hash_token,
    new_email_code,
    new_refresh_token,
    verify_password,
)
from app.db.base import utcnow
from app.db.models import AuditLog, AuthSession, EmailToken, EmailTokenPurpose, User, UserStatus
from app.providers.ports import EmailMessage
from app.services import notification_service as notify

Outbox = list[EmailMessage]


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int


INVALID_CODE = AppError(400, "INVALID_OR_EXPIRED_CODE", "The code is invalid or has expired.")
INVALID_CREDENTIALS = AppError(401, "INVALID_CREDENTIALS", "Email or password is incorrect.")
INVALID_REFRESH = AppError(401, "INVALID_REFRESH_TOKEN", "Refresh token is invalid or expired.")


def normalize_email(email: str) -> str:
    return email.strip().lower()


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == normalize_email(email)))


def audit(db: Session, action: str, client: ClientInfo | None, user_id: uuid.UUID | None = None, **details) -> None:
    db.add(
        AuditLog(
            actor_user_id=user_id,
            action=action,
            ip_address=client.ip if client else None,
            user_agent=client.user_agent if client else None,
            details=details,
        )
    )


# ---- one-time email codes -------------------------------------------------

def _issue_code(db: Session, user: User, purpose: EmailTokenPurpose) -> str:
    now = utcnow()
    db.execute(
        update(EmailToken)
        .where(EmailToken.user_id == user.id, EmailToken.purpose == purpose, EmailToken.used_at.is_(None))
        .values(used_at=now)
    )
    code = new_email_code()
    db.add(
        EmailToken(
            user_id=user.id,
            purpose=purpose,
            code_hash=hash_email_code(purpose, user.id, code),
            expires_at=now + timedelta(minutes=settings.email_code_ttl_minutes),
        )
    )
    return code


def _consume_code(db: Session, user: User, purpose: EmailTokenPurpose, code: str) -> bool:
    now = utcnow()
    token = db.scalar(
        select(EmailToken)
        .where(
            EmailToken.user_id == user.id,
            EmailToken.purpose == purpose,
            EmailToken.used_at.is_(None),
            EmailToken.expires_at > now,
        )
        .order_by(EmailToken.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if token is None:
        return False
    if not hmac.compare_digest(token.code_hash, hash_email_code(purpose, user.id, code)):
        token.attempts += 1
        if token.attempts >= settings.email_code_max_attempts:
            token.used_at = now  # burn the code after too many wrong guesses
        return False
    token.used_at = now
    return True


# ---- sessions --------------------------------------------------------------

def _start_session(
    db: Session, user: User, audience: str, client: ClientInfo, family_id: uuid.UUID | None = None
) -> tuple[AuthSession, TokenPair]:
    raw = new_refresh_token()
    session = AuthSession(
        user_id=user.id,
        family_id=family_id or uuid.uuid4(),
        audience=audience,
        token_hash=hash_token(raw),
        ip_address=client.ip,
        user_agent=client.user_agent,
        expires_at=utcnow() + timedelta(days=settings.refresh_token_ttl_days),
    )
    db.add(session)
    db.flush()
    access = create_access_token(user.id, user.role, audience, session.family_id)
    return session, TokenPair(access, raw, settings.access_token_ttl_minutes * 60)


def _revoke_sessions(db: Session, *conditions) -> None:
    db.execute(
        update(AuthSession)
        .where(*conditions, AuthSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


# ---- use cases -------------------------------------------------------------

def register(db: Session, first_name: str, last_name: str, email: str, password: str,
             client: ClientInfo, outbox: Outbox) -> None:
    email = normalize_email(email)
    existing = get_user_by_email(db, email)
    if existing is not None:
        # Same response as a new signup (no enumeration); the email goes to the real owner.
        audit(db, "auth.register.duplicate", client, existing.id)
        if not existing.email_verified and existing.status == UserStatus.ACTIVE:
            code = _issue_code(db, existing, EmailTokenPurpose.VERIFY_EMAIL)
            db.commit()
            outbox.append(notify.verification_code(existing, code))
        else:
            db.commit()
            outbox.append(notify.duplicate_registration(existing))
        return

    user = User(first_name=first_name, last_name=last_name, email=email, password_hash=hash_password(password))
    db.add(user)
    try:
        db.flush()
    except IntegrityError:  # concurrent signup with the same email
        db.rollback()
        return
    code = _issue_code(db, user, EmailTokenPurpose.VERIFY_EMAIL)
    audit(db, "auth.register", client, user.id)
    db.commit()
    outbox.append(notify.verification_code(user, code))


def verify_email(db: Session, email: str, code: str, client: ClientInfo) -> None:
    user = get_user_by_email(db, email)
    if user is None or user.email_verified or not _consume_code(db, user, EmailTokenPurpose.VERIFY_EMAIL, code):
        db.commit()  # persist attempt counters
        raise INVALID_CODE
    user.email_verified_at = utcnow()
    audit(db, "auth.email.verified", client, user.id)
    db.commit()


def resend_verification(db: Session, email: str, client: ClientInfo, outbox: Outbox) -> None:
    user = get_user_by_email(db, email)
    if user is None or user.email_verified or user.status != UserStatus.ACTIVE:
        return
    code = _issue_code(db, user, EmailTokenPurpose.VERIFY_EMAIL)
    audit(db, "auth.email.verification_resent", client, user.id)
    db.commit()
    outbox.append(notify.verification_code(user, code))


def login(db: Session, email: str, password: str, client: ClientInfo, outbox: Outbox,
          audience: str = "user") -> TokenPair:
    email = normalize_email(email)
    user = get_user_by_email(db, email)
    now = utcnow()
    action = "admin.login" if audience == "admin" else "auth.login"

    if user is not None and user.locked_until is not None and user.locked_until > now:
        audit(db, f"{action}.failure", client, user.id, reason="locked")
        db.commit()
        retry_after = int((user.locked_until - now).total_seconds()) + 1
        raise AppError(423, "ACCOUNT_LOCKED", "Too many failed sign-in attempts. Try again later.",
                       {"retry_after_seconds": retry_after})

    password_ok = verify_password(password, user.password_hash if user else None)
    if user is not None and not password_ok:
        user.failed_login_count += 1
        if user.failed_login_count >= settings.login_max_failures:
            user.failed_login_count = 0
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            audit(db, "auth.lockout", client, user.id)

    allowed = password_ok and (audience != "admin" or user.is_admin)
    if not allowed:
        reason = "unknown_email" if user is None else ("not_admin" if password_ok else "bad_password")
        audit(db, f"{action}.failure", client, user.id if user else None, email=email, reason=reason)
        db.commit()
        raise INVALID_CREDENTIALS

    if user.status != UserStatus.ACTIVE:
        raise AppError(403, "ACCOUNT_SUSPENDED", "This account is suspended.")

    user.failed_login_count = 0
    user.locked_until = None
    _, pair = _start_session(db, user, audience, client)
    audit(db, f"{action}.success", client, user.id)
    message = notify.new_login(user, now, client.ip, client.user_agent)
    notify.record(db, user, "new_login", f"new_login:{uuid.uuid4()}", message, direct=True)
    db.commit()
    outbox.append(message)
    return pair


def refresh(db: Session, refresh_token: str, client: ClientInfo) -> TokenPair:
    session = db.scalar(
        select(AuthSession).where(AuthSession.token_hash == hash_token(refresh_token)).with_for_update()
    )
    if session is None:
        raise INVALID_REFRESH

    if session.revoked_at is not None:
        if session.replaced_by_id is not None:
            # A rotated token came back: assume theft and kill the whole family.
            _revoke_sessions(db, AuthSession.family_id == session.family_id)
            audit(db, "auth.refresh.reuse_detected", client, session.user_id, family_id=str(session.family_id))
            db.commit()
            raise AppError(401, "REFRESH_TOKEN_REUSED",
                           "Refresh token was already used. This session has been signed out.")
        raise INVALID_REFRESH

    user = db.get(User, session.user_id)
    if (
        session.expires_at <= utcnow()
        or user is None
        or user.status != UserStatus.ACTIVE
        or (session.audience == "admin" and not user.is_admin)
    ):
        raise INVALID_REFRESH

    new_session, pair = _start_session(db, user, session.audience, client, family_id=session.family_id)
    session.revoked_at = utcnow()
    session.replaced_by_id = new_session.id
    db.commit()
    return pair


def logout(db: Session, user: User, family_id: uuid.UUID, client: ClientInfo) -> None:
    _revoke_sessions(db, AuthSession.family_id == family_id, AuthSession.user_id == user.id)
    audit(db, "auth.logout", client, user.id)
    db.commit()


def logout_all(db: Session, user: User, client: ClientInfo) -> None:
    _revoke_sessions(db, AuthSession.user_id == user.id)
    audit(db, "auth.logout_all", client, user.id)
    db.commit()


def forgot_password(db: Session, email: str, client: ClientInfo, outbox: Outbox) -> None:
    user = get_user_by_email(db, email)
    if user is None or user.status != UserStatus.ACTIVE:
        return
    code = _issue_code(db, user, EmailTokenPurpose.PASSWORD_RESET)
    audit(db, "auth.password.reset_requested", client, user.id)
    db.commit()
    outbox.append(notify.password_reset_code(user, code))


def reset_password(db: Session, email: str, code: str, new_password: str,
                   client: ClientInfo, outbox: Outbox) -> None:
    user = get_user_by_email(db, email)
    if user is None or not _consume_code(db, user, EmailTokenPurpose.PASSWORD_RESET, code):
        db.commit()
        raise INVALID_CODE
    user.password_hash = hash_password(new_password)
    user.failed_login_count = 0
    user.locked_until = None
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()  # receiving the code proves mailbox ownership
    _revoke_sessions(db, AuthSession.user_id == user.id)
    audit(db, "auth.password.reset", client, user.id)
    _password_changed(db, user, outbox)


def _password_changed(db: Session, user: User, outbox: Outbox) -> None:
    message = notify.password_changed(user)
    notify.record(db, user, "password_changed", f"password_changed:{uuid.uuid4()}", message, direct=True)
    db.commit()
    outbox.append(message)


def change_password(db: Session, user: User, audience: str, current_password: str, new_password: str,
                    client: ClientInfo, outbox: Outbox) -> TokenPair:
    if not verify_password(current_password, user.password_hash):
        audit(db, "auth.password.change_failed", client, user.id)
        db.commit()
        raise AppError(400, "INVALID_CURRENT_PASSWORD", "Current password is incorrect.")
    if verify_password(new_password, user.password_hash):
        raise AppError(400, "PASSWORD_UNCHANGED", "New password must be different from the current one.")
    user.password_hash = hash_password(new_password)
    _revoke_sessions(db, AuthSession.user_id == user.id)
    _, pair = _start_session(db, user, audience, client)
    audit(db, "auth.password.changed", client, user.id)
    _password_changed(db, user, outbox)
    return pair
