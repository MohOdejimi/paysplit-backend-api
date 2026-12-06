import uuid
from datetime import datetime

from pydantic import BaseModel

from app.api.schemas.money import MoneyResponse
from app.api.schemas.rules import Destination
from app.db.models import SplitExecution, SplitExecutionItem
from app.domain.money import Money


class TransferBrief(BaseModel):
    id: uuid.UUID
    reference: str
    status: str


class SplitItemResponse(BaseModel):
    position: int
    rule_id: uuid.UUID | None
    rule_name: str
    destination: Destination
    method: str
    fixed_amount: MoneyResponse | None
    percentage_bps: int | None
    priority: int
    requested: MoneyResponse
    allocated: MoneyResponse
    status: str
    reason: str | None
    journal_entry_id: uuid.UUID | None
    transfer: TransferBrief | None

    @classmethod
    def of(cls, item: SplitExecutionItem, currency: str) -> "SplitItemResponse":
        m = lambda amount: MoneyResponse.of(Money(amount, currency))  # noqa: E731
        fixed = item.method == "fixed"
        t = item.transfer
        return cls(position=item.position, rule_id=item.rule_id, rule_name=item.rule_name,
                   destination=Destination(type=item.destination_type, id=item.destination_id,
                                           name=item.destination_name),
                   method=item.method, fixed_amount=m(item.value) if fixed else None,
                   percentage_bps=None if fixed else item.value, priority=item.priority,
                   requested=m(item.requested), allocated=m(item.allocated), status=item.status, reason=item.reason,
                   journal_entry_id=item.journal_entry_id,
                   transfer=TransferBrief(id=t.id, reference=t.reference, status=t.status) if t else None)


class SplitResponse(BaseModel):
    id: uuid.UUID
    reference: str
    trigger: str
    status: str
    failure_reason: str | None
    pay_cycle: str
    incoming_payment_id: uuid.UUID | None
    salary_amount: MoneyResponse
    available_amount: MoneyResponse
    total_allocated: MoneyResponse
    remaining: MoneyResponse
    item_count: int
    created_at: datetime
    completed_at: datetime | None

    @classmethod
    def fields_of(cls, e: SplitExecution) -> dict:
        m = lambda amount: MoneyResponse.of(Money(amount, e.currency))  # noqa: E731
        return dict(id=e.id, reference=e.reference, trigger=e.trigger, status=e.status,
                    failure_reason=e.failure_reason, pay_cycle=e.pay_cycle, incoming_payment_id=e.incoming_payment_id,
                    salary_amount=m(e.salary_amount), available_amount=m(e.available_amount),
                    total_allocated=m(e.total_allocated), remaining=m(e.remaining), item_count=len(e.items),
                    created_at=e.created_at, completed_at=e.completed_at)

    @classmethod
    def of(cls, e: SplitExecution) -> "SplitResponse":
        return cls(**cls.fields_of(e))


class SplitDetailResponse(SplitResponse):
    items: list[SplitItemResponse]

    @classmethod
    def of(cls, e: SplitExecution) -> "SplitDetailResponse":
        return cls(**cls.fields_of(e), items=[SplitItemResponse.of(i, e.currency) for i in e.items])
