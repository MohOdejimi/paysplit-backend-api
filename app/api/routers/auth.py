from fastapi import APIRouter, BackgroundTasks, Response

from app.api.schemas.auth import (
    ChangePasswordRequest,
    EmailRequest,
    LoginRequest,
    MessageResponse,
    PasswordPolicyResponse,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    VerifyEmailRequest,
)
from app.core.deps import AnyCtx, Client, DbSession, Email
from app.core.rate_limit import HOUR, MINUTE, limiter
from app.providers.ports import EmailProvider
from app.services import auth_service
from app.services.auth_service import Outbox, TokenPair, normalize_email

router = APIRouter(prefix="/auth", tags=["auth"])

GENERIC_REGISTER = "If this email can be registered, a verification code has been sent."
GENERIC_RESEND = "If this account needs verification, a new code has been sent."
GENERIC_FORGOT = "If an account exists for this email, a password reset code has been sent."


def _send(background: BackgroundTasks, provider: EmailProvider, outbox: Outbox) -> None:
    for message in outbox:
        background.add_task(provider.send, message)


def _tokens(pair: TokenPair) -> TokenResponse:
    return TokenResponse(access_token=pair.access_token, refresh_token=pair.refresh_token, expires_in=pair.expires_in)


@router.get("/password-policy", response_model=PasswordPolicyResponse)
def password_policy() -> PasswordPolicyResponse:
    return PasswordPolicyResponse()


@router.post("/register", status_code=202, response_model=MessageResponse)
def register(body: RegisterRequest, db: DbSession, client: Client, email: Email, background: BackgroundTasks):
    limiter.hit(f"register:ip:{client.ip}", 10, HOUR)
    outbox: Outbox = []
    auth_service.register(db, body.first_name, body.last_name, body.email, body.password, client, outbox)
    _send(background, email, outbox)
    return MessageResponse(message=GENERIC_REGISTER)


@router.post("/verify-email", response_model=MessageResponse)
def verify_email(body: VerifyEmailRequest, db: DbSession, client: Client):
    limiter.hit(f"verify:ip:{client.ip}", 20, 15 * MINUTE)
    limiter.hit(f"verify:email:{normalize_email(body.email)}", 10, 15 * MINUTE)
    auth_service.verify_email(db, body.email, body.code, client)
    return MessageResponse(message="Email verified.")


@router.post("/verify-email/resend", status_code=202, response_model=MessageResponse)
def resend_verification(body: EmailRequest, db: DbSession, client: Client, email: Email,
                        background: BackgroundTasks):
    limiter.hit(f"resend:ip:{client.ip}", 10, HOUR)
    limiter.hit(f"resend:email:{normalize_email(body.email)}", 3, 15 * MINUTE)
    outbox: Outbox = []
    auth_service.resend_verification(db, body.email, client, outbox)
    _send(background, email, outbox)
    return MessageResponse(message=GENERIC_RESEND)


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, db: DbSession, client: Client, email: Email, background: BackgroundTasks):
    limiter.hit(f"login:ip:{client.ip}", 20, 15 * MINUTE)
    limiter.hit(f"login:email:{normalize_email(body.email)}", 10, 15 * MINUTE)
    outbox: Outbox = []
    pair = auth_service.login(db, body.email, body.password, client, outbox)
    _send(background, email, outbox)
    return _tokens(pair)


@router.post("/refresh", response_model=TokenResponse)
def refresh(body: RefreshRequest, db: DbSession, client: Client):
    limiter.hit(f"refresh:ip:{client.ip}", 60, 15 * MINUTE)
    return _tokens(auth_service.refresh(db, body.refresh_token, client))


@router.post("/logout", status_code=204)
def logout(ctx: AnyCtx, db: DbSession, client: Client) -> Response:
    auth_service.logout(db, ctx.user, ctx.session_family_id, client)
    return Response(status_code=204)


@router.post("/logout-all", status_code=204)
def logout_all(ctx: AnyCtx, db: DbSession, client: Client) -> Response:
    auth_service.logout_all(db, ctx.user, client)
    return Response(status_code=204)


@router.post("/password/forgot", status_code=202, response_model=MessageResponse)
def forgot_password(body: EmailRequest, db: DbSession, client: Client, email: Email,
                    background: BackgroundTasks):
    limiter.hit(f"forgot:ip:{client.ip}", 10, HOUR)
    limiter.hit(f"forgot:email:{normalize_email(body.email)}", 3, 15 * MINUTE)
    outbox: Outbox = []
    auth_service.forgot_password(db, body.email, client, outbox)
    _send(background, email, outbox)
    return MessageResponse(message=GENERIC_FORGOT)


@router.post("/password/reset", response_model=MessageResponse)
def reset_password(body: ResetPasswordRequest, db: DbSession, client: Client, email: Email,
                   background: BackgroundTasks):
    limiter.hit(f"reset:ip:{client.ip}", 20, 15 * MINUTE)
    limiter.hit(f"reset:email:{normalize_email(body.email)}", 10, 15 * MINUTE)
    outbox: Outbox = []
    auth_service.reset_password(db, body.email, body.code, body.new_password, client, outbox)
    _send(background, email, outbox)
    return MessageResponse(message="Password reset. Sign in with your new password.")


@router.post("/password/change", response_model=TokenResponse)
def change_password(body: ChangePasswordRequest, ctx: AnyCtx, db: DbSession, client: Client, email: Email,
                    background: BackgroundTasks):
    limiter.hit(f"change:user:{ctx.user.id}", 5, 15 * MINUTE)
    outbox: Outbox = []
    pair = auth_service.change_password(
        db, ctx.user, ctx.audience, body.current_password, body.new_password, client, outbox
    )
    _send(background, email, outbox)
    return _tokens(pair)
