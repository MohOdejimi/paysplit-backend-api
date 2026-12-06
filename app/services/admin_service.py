"""Read models and actions for the admin console."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import (
    Beneficiary,
    IncomingPayment,
    KycVerification,
    SalaryAccount,
    SalaryAccountStatus,
    SplitExecution,
    SplitRule,
    User,
    UserRole,
    UserStatus,
    Wallet,
)
from app.domain.kyc import KycStatus
from app.services import kyc_service, salary_service

USER_NOT_FOUND = AppError(404, "USER_NOT_FOUND", "User not found.")


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason: str | None


def payin_eligibility(user: User, kyc_status: str, account: SalaryAccount | None) -> Eligibility:
    """Whether the user can receive a salary pay-in right now, and the first thing stopping them if not."""
    if user.status != UserStatus.ACTIVE:
        return Eligibility(False, "user_suspended")
    if not user.email_verified:
        return Eligibility(False, "email_not_verified")
    if kyc_status != KycStatus.APPROVED:
        return Eligibility(False, f"kyc_{kyc_status}")
    if account is None:
        return Eligibility(False, "no_salary_account")
    if account.status != SalaryAccountStatus.ACTIVE:
        return Eligibility(False, f"salary_account_{account.status}")
    return Eligibility(True, None)


def _kyc_status_column():
    latest = (select(KycVerification.status).where(KycVerification.user_id == User.id)
              .order_by(KycVerification.created_at.desc()).limit(1).correlate(User).scalar_subquery())
    return func.coalesce(latest, KycStatus.NOT_STARTED)


def overview(db: Session) -> dict:
    customers = User.role == UserRole.USER
    kyc = _kyc_status_column()
    by_kyc = dict(db.execute(select(kyc, func.count()).where(customers).group_by(kyc)).all())
    salary = dict(db.execute(select(IncomingPayment.currency, func.sum(IncomingPayment.amount))
                             .where(IncomingPayment.status == "confirmed")
                             .group_by(IncomingPayment.currency)).all())
    total = db.scalar(select(func.count()).where(customers)) or 0
    verified = by_kyc.get(KycStatus.APPROVED, 0)
    return {
        "total_users": total,
        "verified_users": verified,
        "unverified_users": total - verified,
        "email_verified_users": db.scalar(select(func.count()).where(customers, User.email_verified_at.is_not(None))),
        "users_by_kyc_status": by_kyc,
        "active_salary_accounts": db.scalar(select(func.count()).select_from(SalaryAccount).where(
            SalaryAccount.status == SalaryAccountStatus.ACTIVE)),
        "confirmed_payins": db.scalar(select(func.count()).select_from(IncomingPayment).where(
            IncomingPayment.status == "confirmed")),
        "total_confirmed_salary": {c: int(v) for c, v in salary.items()},
        "split_executions": db.scalar(select(func.count()).select_from(SplitExecution)),
    }


def list_users(db: Session, q: str | None, kyc_status: str | None, page: int, page_size: int
               ) -> tuple[list[tuple[User, str, SalaryAccount | None]], int]:
    query = select(User).where(User.role == UserRole.USER)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.where(or_(User.email.ilike(like, escape="\\"), User.first_name.ilike(like, escape="\\"),
                                User.last_name.ilike(like, escape="\\"), User.phone.ilike(like, escape="\\")))
    if kyc_status:
        query = query.where(_kyc_status_column() == kyc_status)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    users = list(db.scalars(query.order_by(User.created_at.desc(), User.id)
                            .offset((page - 1) * page_size).limit(page_size)))
    accounts = {a.user_id: a for a in db.scalars(select(SalaryAccount).where(
        SalaryAccount.user_id.in_([u.id for u in users])))}
    return [(u, kyc_service.status_of(db, u), accounts.get(u.id)) for u in users], total


def get_user(db: Session, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None or user.role != UserRole.USER:
        raise USER_NOT_FOUND
    return user


def user_detail(db: Session, user: User) -> dict:
    return {
        "kyc": kyc_service.current(db, user),
        "salary_account": salary_service.get(db, user),
        "wallets": list(db.scalars(select(Wallet).where(Wallet.user_id == user.id, Wallet.deleted_at.is_(None))
                                   .order_by(Wallet.created_at))),
        "beneficiaries": list(db.scalars(select(Beneficiary).where(
            Beneficiary.user_id == user.id, Beneficiary.deleted_at.is_(None)).order_by(Beneficiary.created_at))),
        "rules": list(db.scalars(select(SplitRule).where(SplitRule.user_id == user.id, SplitRule.deleted_at.is_(None))
                                 .order_by(SplitRule.priority, SplitRule.created_at))),
        "executions": list(db.scalars(select(SplitExecution).where(SplitExecution.user_id == user.id)
                                      .order_by(SplitExecution.created_at.desc()).limit(20))),
    }


def salary_transactions(db: Session, user_id: uuid.UUID | None, source: str | None, start: datetime | None,
                        end: datetime | None, page: int, page_size: int) -> tuple[list[IncomingPayment], int]:
    query = select(IncomingPayment)
    if user_id:
        query = query.where(IncomingPayment.user_id == user_id)
    if source:
        query = query.where(IncomingPayment.source == source)
    if start:
        query = query.where(IncomingPayment.created_at >= start)
    if end:
        query = query.where(IncomingPayment.created_at < end)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    return list(db.scalars(query.order_by(IncomingPayment.created_at.desc())
                           .offset((page - 1) * page_size).limit(page_size))), total


def payment(db: Session, payment_id: uuid.UUID) -> tuple[IncomingPayment, SplitExecution | None]:
    p = db.get(IncomingPayment, payment_id)
    if p is None:
        raise AppError(404, "PAYIN_NOT_FOUND", "Pay-in not found.")
    return p, db.scalar(select(SplitExecution).where(SplitExecution.incoming_payment_id == p.id))
