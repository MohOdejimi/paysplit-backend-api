from datetime import date, datetime

from app.core.config import settings
from app.db.models import User
from app.domain.money import Money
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


_KYC_RESULT_TEXT = {
    "approved": ("Your identity is verified",
                 "Your identity has been verified. You can now set up your salary account and splits."),
    "pending_review": ("Your identity check is under review",
                       "Your identity check needs a manual review. We'll email you when it's done; "
                       "this usually takes less than one business day."),
    "action_required": ("Action needed on your identity check",
                        "We couldn't complete your identity check. Sign in to PaySplit and submit it again."),
    "rejected": ("We couldn't verify your identity",
                 "We couldn't verify your identity with the details provided."),
}


def kyc_result(user: User, status: str, attempts_left: int) -> EmailMessage:
    subject, body = _KYC_RESULT_TEXT.get(status, _KYC_RESULT_TEXT["action_required"])
    if status == "rejected":
        body += (f" You have {attempts_left} attempt(s) left." if attempts_left > 0
                 else " Contact support to continue.")
    return _msg(user, subject, body)


def upcoming_split(user: User, salary_date: date, rule_lines: list[str]) -> EmailMessage:
    rules = "\n".join(f"- {line}" for line in rule_lines)
    return _msg(
        user,
        "Your salary split runs tomorrow",
        f"Your salary is expected tomorrow, {salary_date:%A %d %B}. When it reaches your PaySplit salary account, "
        f"these rules will run in this order:\n\n{rules}\n\n"
        "Rules that don't fit what's left are skipped, and anything not allocated stays in your salary balance. "
        "To change anything, update your split rules before then.",
    )


def monthly_summary(user: User, month_start: datetime, totals: dict[str, int], currency: str,
                    salary: Money, wallets: list[tuple[str, Money]]) -> EmailMessage:
    def fmt(amount: int) -> str:
        return Money(amount, currency).format()

    lines = [
        f"Salary received: {fmt(totals['received'])} ({totals['payins']} payment(s))",
        f"Moved to wallets: {fmt(totals['to_wallets'])}",
        f"Sent to beneficiaries: {fmt(totals['sent'])}",
        f"Returned to salary (failed or reversed transfers): {fmt(totals['returned'])}",
        f"Splits run: {totals['splits']}",
    ]
    balances = [f"Salary balance: {salary.format()}"] + [f"{name}: {money.format()}" for name, money in wallets]
    return _msg(
        user,
        f"Your PaySplit summary for {month_start:%B %Y}",
        f"Here's how your money moved in {month_start:%B %Y}:\n\n" + "\n".join(lines)
        + "\n\nYour balances now:\n\n" + "\n".join(balances),
    )
