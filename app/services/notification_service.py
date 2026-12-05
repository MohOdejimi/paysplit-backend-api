from datetime import datetime

from app.core.config import settings
from app.db.models import User
from app.providers.ports import EmailMessage


def _msg(user: User, subject: str, body: str) -> EmailMessage:
    text = f"Hi {user.first_name},\n\n{body}\n\n— The PaySplit team"
    return EmailMessage(user.email, f"{user.first_name} {user.last_name}", subject, text)


def verification_code(user: User, code: str) -> EmailMessage:
    return _msg(
        user,
        "Verify your PaySplit email",
        f"Your verification code is {code}. It expires in "
        f"{settings.email_code_ttl_minutes} minutes.\n\nIf you didn't create a PaySplit account, ignore this email.",
    )


def password_reset_code(user: User, code: str) -> EmailMessage:
    return _msg(
        user,
        "Reset your PaySplit password",
        f"Your password reset code is {code}. It expires in "
        f"{settings.email_code_ttl_minutes} minutes.\n\nIf you didn't request this, you can ignore this email; "
        "your password has not changed.",
    )


def duplicate_registration(user: User) -> EmailMessage:
    return _msg(
        user,
        "Someone tried to register with your email",
        "Someone tried to create a PaySplit account with this email address, but you already have one. "
        "If this was you, sign in or reset your password instead. If not, no action is needed.",
    )


def new_login(user: User, when: datetime, ip: str | None, user_agent: str | None) -> EmailMessage:
    return _msg(
        user,
        "New sign-in to your PaySplit account",
        f"Your account was signed in to at {when:%Y-%m-%d %H:%M UTC}.\n"
        f"IP address: {ip or 'unknown'}\nDevice: {user_agent or 'unknown'}\n\n"
        "If this wasn't you, reset your password immediately.",
    )


def password_changed(user: User) -> EmailMessage:
    return _msg(
        user,
        "Your PaySplit password was changed",
        "Your password was just changed and all other sessions were signed out. "
        "If you didn't do this, reset your password immediately and contact support.",
    )
