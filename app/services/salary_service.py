import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import ClientInfo
from app.core.errors import AppError
from app.core.security import hash_identifier
from app.db.base import utcnow
from app.db.models import (
    IncomingPayment,
    KycIdType,
    PayinSource,
    SalaryAccount,
    SalaryAccountStatus,
    SplitExecution,
    User,
    WebhookEvent,
)
from app.domain.money import Money
from app.providers.flutterwave import FlutterwaveEvent
from app.providers.payments import PaymentRouter
from app.providers.ports import PaymentError, PaymentProvider, VerifiedCharge, VirtualAccountRequest
from app.services import kyc_service, ledger_service
from app.services import notification_service as notify
from app.services.auth_service import audit

logger = logging.getLogger("paysplit.salary")


def get(db: Session, user: User) -> SalaryAccount | None:
    return db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == user.id))


def is_active(db: Session, user: User) -> bool:
    account = get(db, user)
    return bool(account and account.status == SalaryAccountStatus.ACTIVE)


def balance(db: Session, account: SalaryAccount) -> Money:
    return ledger_service.balance(db, ledger_service.salary_account(db, account.user_id, account.currency))


def payments(db: Session, user: User, limit: int = 50) -> list[IncomingPayment]:
    return list(db.scalars(
        select(IncomingPayment).where(IncomingPayment.user_id == user.id)
        .order_by(IncomingPayment.confirmed_at.desc()).limit(limit)
    ))


def _new_ref() -> str:
    return f"psva_{uuid.uuid4().hex}"


def provision(db: Session, user: User, router: PaymentRouter, nin: str, client: ClientInfo) -> SalaryAccount:
    """Idempotent: an active account is returned as is; a failed one is retried with a fresh reference."""
    account = get(db, user)
    if account and account.status == SalaryAccountStatus.ACTIVE:
        return account

    verification = kyc_service.current(db, user)
    if (verification is None or verification.id_type != KycIdType.NIN
            or hash_identifier(verification.id_type, nin) != verification.id_number_hash):
        raise AppError(422, "NIN_MISMATCH", "Enter the NIN you verified your identity with.")

    provider = router.for_country(user.country)
    if account is None:
        account = SalaryAccount(user_id=user.id, provider=provider.name, currency=provider.currency,
                                provider_account_ref=_new_ref(), status=SalaryAccountStatus.PENDING)
        db.add(account)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return provision(db, user, router, nin, client)
    elif account.status == SalaryAccountStatus.FAILED:
        account.provider_account_ref = _new_ref()
        account.status = SalaryAccountStatus.PENDING
        db.commit()

    try:
        created = provider.provision_virtual_account(VirtualAccountRequest(
            reference=account.provider_account_ref, email=user.email, first_name=user.first_name,
            last_name=user.last_name, phone=user.phone, nin=nin, currency=account.currency,
        ))
    except PaymentError as exc:
        account.status = SalaryAccountStatus.FAILED
        account.failure_reason = str(exc)[:255]
        audit(db, "salary_account.failed", client, user.id, provider=provider.name, reason=account.failure_reason)
        db.commit()
        if exc.retryable:
            raise AppError(503, "PAYMENT_PROVIDER_UNAVAILABLE", "Couldn't reach the bank partner. Try again shortly.")
        raise AppError(502, "SALARY_ACCOUNT_FAILED", "The bank partner couldn't create your account.",
                       details={"provider_message": account.failure_reason})

    account.account_number = created.account_number
    account.account_name = created.account_name
    account.bank_name = created.bank_name
    account.provider_order_ref = created.order_ref
    account.status = SalaryAccountStatus.ACTIVE
    account.failure_reason = None
    account.activated_at = utcnow()
    ledger_service.salary_account(db, user.id, account.currency)
    audit(db, "salary_account.created", client, user.id, provider=provider.name)
    db.commit()
    return account


# ---- pay-ins ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class PayinOutcome:
    status: str  # recorded | duplicate | unmatched | ignored
    payment: IncomingPayment | None = None
    split: "SplitExecution | None" = None


def store_event(db: Session, provider: str, key: str, event_type: str, payload: dict | None) -> WebhookEvent:
    """Persist the raw event once; a redelivery returns the stored row."""
    query = select(WebhookEvent).where(WebhookEvent.provider == provider, WebhookEvent.event_key == key)
    if existing := db.scalar(query):
        return existing
    event = WebhookEvent(provider=provider, event_key=key, event_type=event_type, payload=payload)
    try:
        with db.begin_nested():
            db.add(event)
    except IntegrityError:
        return db.scalars(query).one()
    db.commit()
    return event


def _find_account(db: Session, provider: str, charge: VerifiedCharge) -> SalaryAccount | None:
    refs = [r for r in (charge.tx_ref, charge.flw_ref) if r]
    if refs:
        account = db.scalar(select(SalaryAccount).where(
            SalaryAccount.provider == provider,
            or_(SalaryAccount.provider_account_ref.in_(refs), SalaryAccount.provider_order_ref.in_(refs)),
        ))
        if account:
            return account
    if charge.customer_email:
        return db.scalar(select(SalaryAccount).join(User, User.id == SalaryAccount.user_id).where(
            SalaryAccount.provider == provider, User.email == charge.customer_email.strip().lower()))
    return None


def _finish(db: Session, event: WebhookEvent | None, error: str | None = None) -> None:
    if event is not None:
        event.processed_at = utcnow()
        event.error = error


def record_payin(db: Session, provider: str, charge: VerifiedCharge, source: PayinSource,
                 event: WebhookEvent | None = None) -> PayinOutcome:
    """Exactly one incoming_payment + salary_received entry per provider transaction, however often it's seen."""
    query = select(IncomingPayment).where(IncomingPayment.provider == provider,
                                          IncomingPayment.provider_transaction_id == charge.transaction_id)
    if existing := db.scalar(query):
        _finish(db, event)
        db.commit()
        return PayinOutcome("duplicate", existing)
    if charge.status != "succeeded":
        _finish(db, event, f"charge status {charge.status}")
        db.commit()
        return PayinOutcome("ignored")

    account = _find_account(db, provider, charge)
    if account is None or account.status != SalaryAccountStatus.ACTIVE or account.currency != charge.currency:
        logger.warning("Unmatched %s pay-in transaction=%s", provider, charge.transaction_id)
        _finish(db, event, "no matching active salary account")
        db.commit()
        return PayinOutcome("unmatched")

    try:
        with db.begin_nested():
            entry = ledger_service.record_salary_received(
                db, account.user_id, Money(charge.amount, charge.currency),
                reference=f"payin:{provider}:{charge.transaction_id}")
            payment = IncomingPayment(
                user_id=account.user_id, salary_account_id=account.id, provider=provider,
                provider_transaction_id=charge.transaction_id, provider_reference=charge.flw_ref,
                amount=charge.amount, currency=charge.currency, status="confirmed", source=source,
                payer_name=(charge.payer_name or "")[:200] or None, narration=(charge.narration or "")[:255] or None,
                journal_entry_id=entry.id, raw_event_id=event.id if event else None,
            )
            db.add(payment)
    except IntegrityError:
        db.rollback()
        return PayinOutcome("duplicate", db.scalars(query).one())
    _finish(db, event)
    audit(db, "payin.recorded", None, account.user_id, provider=provider, transaction_id=charge.transaction_id,
          amount=charge.amount, currency=charge.currency, source=source)
    user = db.get(User, account.user_id)
    notify.record(db, user, "salary_received", f"salary_received:{payment.id}",
                  notify.salary_received(user, Money(payment.amount, payment.currency), payment.payer_name),
                  incoming_payment_id=payment.id, amount=payment.amount, currency=payment.currency)
    db.commit()
    return PayinOutcome("recorded", payment, _auto_split(db, payment))


def _auto_split(db: Session, payment: IncomingPayment) -> "SplitExecution | None":
    """The pay-in is already committed; if the split fails, the money waits in salary for a retry or run-now."""
    from app.services import split_service
    try:
        return split_service.run_for_payment(db, payment)
    except Exception:
        db.rollback()
        logger.exception("Automatic split failed for payment=%s", payment.id)
        return None


def handle_flutterwave_charge(db: Session, provider: PaymentProvider, event: FlutterwaveEvent,
                              payload: dict) -> PayinOutcome:
    if not event.provider_id:
        return PayinOutcome("ignored")
    stored = store_event(db, provider.name, f"charge:{event.provider_id}", event.event or "charge", payload)
    if stored.processed_at is not None:
        return PayinOutcome("duplicate")
    # The webhook body is only a hint (verif-hash doesn't sign it): amount and status come from the API.
    charge = provider.verify_transaction(event.provider_id)
    if charge.status == "pending":
        raise PaymentError("Charge is still pending at the provider", retryable=True)
    return record_payin(db, provider.name, charge, PayinSource.WEBHOOK, stored)


def simulate_payin(db: Session, user: User, amount: int, currency: str,
                   transaction_id: str | None = None, payer_name: str | None = None) -> PayinOutcome:
    account = get(db, user)
    if account is None or account.status != SalaryAccountStatus.ACTIVE:
        raise AppError(409, "SALARY_ACCOUNT_REQUIRED", "This user has no active salary account.")
    transaction_id = transaction_id or f"sim-{uuid.uuid4().hex[:16]}"
    payload = {"event": "charge.completed", "simulated": True, "data": {
        "id": transaction_id, "tx_ref": account.provider_account_ref, "flw_ref": f"SIM-{transaction_id}",
        "amount": str(amount), "currency": currency, "status": "successful", "payment_type": "bank_transfer",
        "customer": {"email": user.email}, "meta": {"originatorname": payer_name}}}
    stored = store_event(db, account.provider, f"charge:{transaction_id}", "charge.completed", payload)
    charge = VerifiedCharge(transaction_id=transaction_id, status="succeeded", amount=amount, currency=currency,
                            tx_ref=account.provider_account_ref, flw_ref=f"SIM-{transaction_id}",
                            customer_email=user.email, payer_name=payer_name, narration="Simulated salary pay-in")
    return record_payin(db, account.provider, charge, PayinSource.SIMULATED, stored)
