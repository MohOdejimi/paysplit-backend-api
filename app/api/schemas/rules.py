import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.api.schemas.money import MoneyResponse
from app.db.models import DestinationType, RuleStatus, SplitRule
from app.domain.money import Money
from app.domain.split_engine import Method, SplitPlan

RuleName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
FixedAmount = Annotated[int, Field(gt=0, le=10_000_000_000, description="Minor units (kobo for NGN)")]
Bps = Annotated[int, Field(gt=0, le=10_000, description="Basis points: 1050 = 10.50%")]
Priority = Annotated[int, Field(ge=1, le=10, description="1 runs first")]


def _consistent(method, fixed_amount, percentage_bps) -> None:
    if method == Method.FIXED and (fixed_amount is None or percentage_bps is not None):
        raise ValueError("A fixed rule needs fixed_amount and no percentage_bps")
    if method == Method.PERCENTAGE and (percentage_bps is None or fixed_amount is not None):
        raise ValueError("A percentage rule needs percentage_bps and no fixed_amount")


class SplitRuleCreateRequest(BaseModel):
    name: RuleName
    destination_type: DestinationType
    destination_id: uuid.UUID
    method: Method
    fixed_amount: FixedAmount | None = None
    percentage_bps: Bps | None = None
    priority: Priority = 5
    activate: bool = Field(False, description="Create as active instead of draft (needs approved KYC)")

    @model_validator(mode="after")
    def _check(self) -> "SplitRuleCreateRequest":
        _consistent(self.method, self.fixed_amount, self.percentage_bps)
        return self


class SplitRuleUpdateRequest(BaseModel):
    """Destination can't change: delete the rule and create a new one instead."""

    name: RuleName | None = None
    method: Method | None = None
    fixed_amount: FixedAmount | None = None
    percentage_bps: Bps | None = None
    priority: Priority | None = None

    @field_validator("name", "method", "priority")
    @classmethod
    def _not_null(cls, value):
        if value is None:
            raise ValueError("Cannot be null")
        return value


class SplitRuleBrief(BaseModel):
    id: uuid.UUID
    name: str
    method: str
    fixed_amount: MoneyResponse | None
    percentage_bps: int | None
    percentage: str | None
    priority: int
    status: str

    @classmethod
    def fields_of(cls, rule: SplitRule) -> dict:
        return dict(
            id=rule.id, name=rule.name, method=rule.method,
            fixed_amount=MoneyResponse.of(Money(rule.fixed_amount, rule.currency)) if rule.fixed_amount else None,
            percentage_bps=rule.percentage_bps,
            percentage=f"{Decimal(rule.percentage_bps).scaleb(-2):.2f}%" if rule.percentage_bps else None,
            priority=rule.priority, status=rule.status)

    @classmethod
    def of(cls, rule: SplitRule | None) -> "SplitRuleBrief | None":
        return cls(**cls.fields_of(rule)) if rule else None


class Destination(BaseModel):
    type: str
    id: uuid.UUID
    name: str | None


class SplitRuleResponse(SplitRuleBrief):
    destination: Destination
    currency: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def build(cls, rule: SplitRule, destination_name: str | None) -> "SplitRuleResponse":
        return cls(**cls.fields_of(rule), currency=rule.currency, created_at=rule.created_at,
                   updated_at=rule.updated_at,
                   destination=Destination(type=rule.destination_type, id=rule.destination_id, name=destination_name))


class PreviewItem(BaseModel):
    rule_id: uuid.UUID
    rule_name: str
    destination_type: str
    destination_id: uuid.UUID
    method: str
    priority: int
    requested: MoneyResponse
    allocated: MoneyResponse
    status: str
    reason: str | None


class SplitPreviewResponse(BaseModel):
    salary_amount: MoneyResponse
    items: list[PreviewItem]
    total_allocated: MoneyResponse
    remaining: MoneyResponse
    active_percentage_bps: int

    @classmethod
    def of(cls, plan: SplitPlan, currency: str, active_bps: int) -> "SplitPreviewResponse":
        m = lambda amount: MoneyResponse.of(Money(amount, currency))  # noqa: E731
        return cls(
            salary_amount=m(plan.salary_amount), total_allocated=m(plan.total_allocated), remaining=m(plan.remaining),
            active_percentage_bps=active_bps,
            items=[PreviewItem(rule_id=i.rule.id, rule_name=i.rule.name, destination_type=i.rule.destination_type,
                               destination_id=i.rule.destination_id, method=i.rule.method, priority=i.rule.priority,
                               requested=m(i.requested), allocated=m(i.allocated), status=i.status, reason=i.reason)
                   for i in plan.items])


RuleStatusFilter = RuleStatus
