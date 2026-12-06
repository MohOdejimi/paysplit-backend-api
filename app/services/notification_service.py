import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.base import utcnow
from app.db.models import EmailStatus, Notification, User
from app.domain.money import Money
from app.providers.ports import EmailMessage, EmailProvider

logger = logging.getLogger(__name__)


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


def _mask(account_number: str | None) -> str:
    return f"****{account_number[-4:]}" if account_number else "****"


def salary_received(user: User, amount: Money, payer: str | None) -> EmailMessage:
    source = f" from {payer}" if payer else ""
    return _msg(user, f"Salary received: {amount.format()}",
                f"{amount.format()} has arrived in your PaySplit salary account{source}. "
                "Your active split rules will run on it now.")


def split_executed(user: User, status: str, allocated: Money, remaining: Money, lines: list[str]) -> EmailMessage:
    heading = {"successful": "Your salary split is complete", "pending": "Your salary split is running",
               "partially_completed": "Your salary split partly completed",
               "failed": "Your salary split didn't allocate anything"}.get(status, "Your salary split ran")
    body = f"{allocated.format()} was allocated and {remaining.format()} stays in your salary balance.\n\n"
    body += "\n".join(f"- {line}" for line in lines)
    if status == "pending":
        body += "\n\nBeneficiary transfers are on their way; you'll get a receipt for each one."
    return _msg(user, heading, body)


def insufficient_funds(user: User, skipped: list[str], remaining: Money) -> EmailMessage:
    rules = "\n".join(f"- {name}" for name in skipped)
    return _msg(user, "Some split rules were skipped",
                f"There wasn't enough left in your salary to cover these rules, so they were skipped:\n\n{rules}\n\n"
                f"{remaining.format()} is still in your salary balance. You can top up and use Run now, "
                "or adjust the rules.")


def transfer_receipt(user: User, amount: Money, name: str, account_number: str, reference: str) -> EmailMessage:
    return _msg(user, f"Sent {amount.format()} to {name}",
                f"Your transfer of {amount.format()} to {name} ({_mask(account_number)}) was successful.\n"
                f"Reference: {reference}")


def transfer_failed(user: User, amount: Money, name: str, account_number: str, status: str,
                    reason: str | None) -> EmailMessage:
    what = "was reversed" if status == "reversed" else "failed"
    return _msg(user, f"Transfer to {name} {what}",
                f"Your transfer of {amount.format()} to {name} ({_mask(account_number)}) {what}"
                f"{f' ({reason})' if reason else ''}. The money is back in your salary balance.")


def transfer_retrying(user: User, amount: Money, name: str, account_number: str, attempt: int) -> EmailMessage:
    return _msg(user, f"Retrying your transfer to {name}",
                f"We couldn't reach the bank on attempt {attempt} for your {amount.format()} transfer to {name} "
                f"({_mask(account_number)}). We'll retry automatically with the same reference, so it can't be "
                "paid twice.")


# --- In-app notifications, preferences and the email outbox ---

@dataclass(frozen=True)
class Kind:
    label: str
    mandatory: bool  # security and money-safety emails can't be turned off


KINDS: dict[str, Kind] = {
    "new_login": Kind("New sign-in", True),
    "password_changed": Kind("Password changed", True),
    "kyc_result": Kind("Identity verification result", True),
    "transfer_failed": Kind("Transfer failed or reversed", True),
    "salary_received": Kind("Salary received", False),
    "split_executed": Kind("Split executed", False),
    "insufficient_funds": Kind("Rules skipped for insufficient funds", False),
    "transfer_receipt": Kind("Transfer receipt", False),
    "transfer_retrying": Kind("Transfer retrying", False),
    "upcoming_split": Kind("Upcoming split reminder", False),
    "monthly_summary": Kind("Monthly summary", False),
}
MAX_EMAIL_ATTEMPTS = 5
EMAIL_BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(hours=1))


def email_enabled(user: User, type: str) -> bool:
    kind = KINDS[type]
    return kind.mandatory or bool((user.notification_preferences or {}).get(type, True))


def record(db: Session, user: User, type: str, dedupe_key: str, message: EmailMessage, direct: bool = False,
           **payload) -> Notification | None:
    """Adds the notification to the caller's transaction, so it exists if and only if the event commits.
    Returns None when this event was already recorded. `direct` marks emails the caller sent itself."""
    if db.scalar(select(Notification.id).where(Notification.dedupe_key == dedupe_key)):
        return None
    status = (EmailStatus.DIRECT if direct else
              EmailStatus.PENDING if email_enabled(user, type) else EmailStatus.SKIPPED)
    notification = Notification(user_id=user.id, type=type, title=message.subject[:150], body=message.text,
                                payload={k: str(v) if isinstance(v, uuid.UUID) else v for k, v in payload.items()},
                                dedupe_key=dedupe_key[:150], email_status=status)
    try:
        with db.begin_nested():
            db.add(notification)
            db.flush()
    except IntegrityError:
        return None
    return notification


def deliver(db: Session, email: EmailProvider, limit: int = 50, now: datetime | None = None) -> dict[str, int]:
    """The outbox sender: emails pending notifications, retrying failures with backoff."""
    now = now or utcnow()
    query = (select(Notification).where(Notification.email_status == EmailStatus.PENDING,
                                        (Notification.next_attempt_at.is_(None)) | (Notification.next_attempt_at <= now))
             .order_by(Notification.created_at).limit(limit).with_for_update(skip_locked=True))
    counts = {"sent": 0, "retrying": 0, "failed": 0}
    for n in db.scalars(query).all():
        user = db.get(User, n.user_id)
        n.email_attempts += 1
        try:
            email.send(EmailMessage(user.email, f"{user.first_name} {user.last_name}", n.title, n.body))
        except Exception as exc:
            logger.warning("Notification email failed id=%s: %s", n.id, type(exc).__name__)
            n.email_error = f"{type(exc).__name__}: {exc}"[:255]
            if n.email_attempts >= MAX_EMAIL_ATTEMPTS:
                n.email_status, n.next_attempt_at = EmailStatus.FAILED, None
                counts["failed"] += 1
            else:
                n.next_attempt_at = now + EMAIL_BACKOFF[min(n.email_attempts, len(EMAIL_BACKOFF)) - 1]
                counts["retrying"] += 1
        else:
            n.email_status, n.sent_at, n.email_error, n.next_attempt_at = EmailStatus.SENT, utcnow(), None, None
            counts["sent"] += 1
    db.commit()
    return counts
