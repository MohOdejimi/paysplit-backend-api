"""GET /me/export: everything PaySplit holds about the user, minus secrets (password and token hashes,
encrypted ID numbers)."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import (
    AuditLog,
    AuthSession,
    Beneficiary,
    IncomingPayment,
    KycVerification,
    SalaryAccount,
    SplitExecution,
    SplitExecutionItem,
    SplitRule,
    Transfer,
    TransferAttempt,
    User,
    Wallet,
)
from app.services import transaction_service
from app.services.transaction_service import Filters

SECRET_COLUMNS = {"password_hash", "token_hash", "id_number_hash", "id_number_encrypted", "failed_login_count",
                  "locked_until", "replaced_by_id", "family_id", "raw_event_id"}


def _value(v):
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, datetime | date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def _row(obj) -> dict:
    return {c.key: _value(getattr(obj, c.key)) for c in obj.__table__.columns if c.key not in SECRET_COLUMNS}


def _all(db: Session, model, *where) -> list[dict]:
    return [_row(r) for r in db.scalars(select(model).where(*where).order_by(model.created_at))]


def export(db: Session, user: User) -> dict:
    transfer_ids = select(Transfer.id).where(Transfer.user_id == user.id)
    executions = select(SplitExecution.id).where(SplitExecution.user_id == user.id)
    cursor, transactions = None, []
    while True:
        txns, cursor = transaction_service.list_transactions(db, user, Filters(), cursor, 100)
        transactions += [{"id": str(t.id), "type": t.type, "direction": t.direction, "status": t.status,
                          "amount": t.amount.amount, "currency": t.amount.currency, "description": t.description,
                          "reference": t.reference, "created_at": t.created_at.isoformat()} for t in txns]
        if cursor is None:
            break
    data = {
        "exported_at": utcnow().isoformat(),
        "profile": _row(user),
        "kyc_verifications": _all(db, KycVerification, KycVerification.user_id == user.id),
        "salary_account": _all(db, SalaryAccount, SalaryAccount.user_id == user.id),
        "incoming_payments": _all(db, IncomingPayment, IncomingPayment.user_id == user.id),
        "wallets": _all(db, Wallet, Wallet.user_id == user.id),
        "beneficiaries": _all(db, Beneficiary, Beneficiary.user_id == user.id),
        "split_rules": _all(db, SplitRule, SplitRule.user_id == user.id),
        "split_executions": _all(db, SplitExecution, SplitExecution.user_id == user.id),
        "split_execution_items": _all(db, SplitExecutionItem, SplitExecutionItem.execution_id.in_(executions)),
        "transfers": _all(db, Transfer, Transfer.user_id == user.id),
        "transfer_attempts": _all(db, TransferAttempt, TransferAttempt.transfer_id.in_(transfer_ids)),
        "transactions": transactions,
        "sessions": _all(db, AuthSession, AuthSession.user_id == user.id),
        "audit_log": _all(db, AuditLog, AuditLog.actor_user_id == user.id),
    }
    return data
