import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import ClientInfo
from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import DestinationType, RuleStatus, SplitRule, User
from app.domain.split_engine import BPS_PER_WHOLE, Method, RuleSpec, SplitPlan, plan_split
from app.services import beneficiary_service, wallet_service
from app.services.auth_service import audit

_TRANSITIONS = {
    "activate": ({RuleStatus.DRAFT, RuleStatus.PAUSED}, RuleStatus.ACTIVE),
    "resume": ({RuleStatus.PAUSED}, RuleStatus.ACTIVE),
    "pause": ({RuleStatus.ACTIVE}, RuleStatus.PAUSED),
}


def _live(user: User):
    return select(SplitRule).where(SplitRule.user_id == user.id, SplitRule.deleted_at.is_(None))


def get(db: Session, user: User, rule_id: uuid.UUID) -> SplitRule:
    rule = db.scalar(_live(user).where(SplitRule.id == rule_id))
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "Split rule not found.")
    return rule


def for_destination(db: Session, user: User, destination_type: str, destination_id: uuid.UUID) -> SplitRule | None:
    return db.scalar(_live(user).where(SplitRule.destination_type == destination_type,
                                       SplitRule.destination_id == destination_id))


def destination(db: Session, user: User, destination_type: str, destination_id: uuid.UUID):
    if destination_type == DestinationType.WALLET:
        return wallet_service.get(db, user, destination_id)
    return beneficiary_service.get(db, user, destination_id)


def destination_label(db: Session, rule: SplitRule) -> str | None:
    from app.db.models import Beneficiary, Wallet
    if rule.destination_type == DestinationType.WALLET:
        return db.scalar(select(Wallet.name).where(Wallet.id == rule.destination_id))
    b = db.get(Beneficiary, rule.destination_id)
    return (b.nickname or b.account_name) if b else None


def _check_value(method: str, fixed_amount: int | None, percentage_bps: int | None) -> None:
    if method == Method.FIXED and (fixed_amount is None or percentage_bps is not None):
        raise AppError(422, "RULE_VALUE_INVALID", "A fixed rule needs fixed_amount and no percentage_bps.")
    if method == Method.PERCENTAGE and (percentage_bps is None or fixed_amount is not None):
        raise AppError(422, "RULE_VALUE_INVALID", "A percentage rule needs percentage_bps and no fixed_amount.")


def active_percentage_bps(db: Session, user: User, exclude: uuid.UUID | None = None) -> int:
    query = select(func.coalesce(func.sum(SplitRule.percentage_bps), 0)).where(
        SplitRule.user_id == user.id, SplitRule.deleted_at.is_(None), SplitRule.status == RuleStatus.ACTIVE,
        SplitRule.method == Method.PERCENTAGE)
    if exclude:
        query = query.where(SplitRule.id != exclude)
    return db.scalar(query)


def _check_budget(db: Session, user: User, rule: SplitRule) -> None:
    if rule.status != RuleStatus.ACTIVE or rule.method != Method.PERCENTAGE:
        return
    others = active_percentage_bps(db, user, exclude=rule.id)
    if others + rule.percentage_bps > BPS_PER_WHOLE:
        raise AppError(422, "PERCENTAGE_OVER_100", "Active percentage rules would add up to more than 100%.",
                       {"active_total_bps": others, "requested_bps": rule.percentage_bps,
                        "available_bps": BPS_PER_WHOLE - others})


def _lock_rules(db: Session, user: User) -> None:
    # Serialises budget checks per user on Postgres; a no-op on SQLite.
    db.execute(select(User.id).where(User.id == user.id).with_for_update())


def _flush(db: Session, rule: SplitRule) -> None:
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        existing = db.scalar(select(SplitRule.id).where(
            SplitRule.destination_type == rule.destination_type, SplitRule.destination_id == rule.destination_id,
            SplitRule.deleted_at.is_(None)))
        raise AppError(409, "RULE_EXISTS_FOR_DESTINATION", "This destination already has a split rule.",
                       {"existing_rule_id": str(existing) if existing else None})


def create(db: Session, user: User, data: dict, client: ClientInfo) -> SplitRule:
    target = destination(db, user, data["destination_type"], data["destination_id"])
    _check_value(data["method"], data.get("fixed_amount"), data.get("percentage_bps"))
    if existing := for_destination(db, user, data["destination_type"], data["destination_id"]):
        raise AppError(409, "RULE_EXISTS_FOR_DESTINATION", "This destination already has a split rule.",
                       {"existing_rule_id": str(existing.id)})
    _lock_rules(db, user)
    rule = SplitRule(user_id=user.id, name=data["name"], destination_type=data["destination_type"],
                     destination_id=target.id, method=data["method"], fixed_amount=data.get("fixed_amount"),
                     percentage_bps=data.get("percentage_bps"), currency=target.currency,
                     priority=data.get("priority", 5),
                     status=RuleStatus.ACTIVE if data.get("activate") else RuleStatus.DRAFT)
    db.add(rule)
    _flush(db, rule)
    _check_budget(db, user, rule)
    audit(db, "split_rule.created", client, user.id, rule_id=str(rule.id), status=rule.status)
    db.commit()
    return rule


def update(db: Session, user: User, rule: SplitRule, changes: dict, client: ClientInfo) -> SplitRule:
    _lock_rules(db, user)
    if "method" in changes:
        # Switching method drops the old value unless the client sent it again.
        rule.method = changes["method"]
        rule.fixed_amount = changes.get("fixed_amount")
        rule.percentage_bps = changes.get("percentage_bps")
    else:
        for field in ("fixed_amount", "percentage_bps"):
            if field in changes:
                setattr(rule, field, changes[field])
    for field in ("name", "priority"):
        if field in changes:
            setattr(rule, field, changes[field])
    _check_value(rule.method, rule.fixed_amount, rule.percentage_bps)
    _check_budget(db, user, rule)
    audit(db, "split_rule.updated", client, user.id, rule_id=str(rule.id), fields=sorted(changes))
    db.commit()
    return rule


def transition(db: Session, user: User, rule: SplitRule, action: str, client: ClientInfo) -> SplitRule:
    allowed, target = _TRANSITIONS[action]
    if rule.status == target:
        return rule
    if rule.status not in allowed:
        raise AppError(409, "INVALID_RULE_STATE", f"Can't {action} a {rule.status} rule.", {"status": rule.status})
    _lock_rules(db, user)
    if target == RuleStatus.ACTIVE:
        destination(db, user, rule.destination_type, rule.destination_id)
    rule.status = target
    _check_budget(db, user, rule)
    audit(db, f"split_rule.{action}", client, user.id, rule_id=str(rule.id))
    db.commit()
    return rule


def delete(db: Session, user: User, rule: SplitRule, client: ClientInfo) -> None:
    rule.deleted_at = utcnow()
    audit(db, "split_rule.deleted", client, user.id, rule_id=str(rule.id))
    db.commit()


def list_rules(db: Session, user: User, status: str | None, page: int, page_size: int) -> tuple[list[SplitRule], int]:
    query = _live(user)
    if status:
        query = query.where(SplitRule.status == status)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(SplitRule.priority, SplitRule.created_at, SplitRule.id)
                       .offset((page - 1) * page_size).limit(page_size))
    return list(items), total


def has_active_rule(db: Session, user: User) -> bool:
    return db.scalar(_live(user).where(SplitRule.status == RuleStatus.ACTIVE).limit(1)) is not None


def spec(rule: SplitRule) -> RuleSpec:
    return RuleSpec(id=rule.id, name=rule.name, destination_type=rule.destination_type,
                    destination_id=rule.destination_id, method=Method(rule.method), value=rule.value,
                    priority=rule.priority, created_at=rule.created_at)


def active_rules(db: Session, user: User) -> list[SplitRule]:
    return list(db.scalars(_live(user).where(SplitRule.status == RuleStatus.ACTIVE)))


def preview(db: Session, user: User, amount: int) -> SplitPlan:
    return plan_split(amount, amount, [spec(r) for r in active_rules(db, user)])
