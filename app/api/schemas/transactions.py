import uuid
from datetime import date, datetime

from pydantic import BaseModel

from app.api.schemas.money import MoneyResponse
from app.services.statement_service import Section, Statement
from app.services.transaction_service import Party, Txn


class PartyResponse(BaseModel):
    kind: str
    id: uuid.UUID | None
    name: str

    @classmethod
    def of(cls, p: Party) -> "PartyResponse":
        return cls(kind=p.kind, id=p.id, name=p.name)


class TransactionResponse(BaseModel):
    id: uuid.UUID
    type: str
    direction: str
    status: str
    amount: MoneyResponse
    description: str
    source: PartyResponse
    destination: PartyResponse
    reference: str
    created_at: datetime

    @classmethod
    def fields_of(cls, t: Txn) -> dict:
        return dict(id=t.id, type=t.type, direction=t.direction, status=t.status, amount=MoneyResponse.of(t.amount),
                    description=t.description, source=PartyResponse.of(t.source),
                    destination=PartyResponse.of(t.destination), reference=t.reference, created_at=t.created_at)

    @classmethod
    def of(cls, t: Txn) -> "TransactionResponse":
        return cls(**cls.fields_of(t))


class TransactionDetailResponse(TransactionResponse):
    fee: MoneyResponse
    provider_reference: str | None
    failure_reason: str | None
    rule_id: uuid.UUID | None
    rule_name: str | None
    split_execution_id: uuid.UUID | None
    split_reference: str | None
    transfer_id: uuid.UUID | None
    incoming_payment_id: uuid.UUID | None
    completed_at: datetime | None

    @classmethod
    def of(cls, t: Txn) -> "TransactionDetailResponse":
        return cls(**cls.fields_of(t), fee=MoneyResponse.of(t.fee), provider_reference=t.provider_reference,
                   failure_reason=t.failure_reason, rule_id=t.rule_id, rule_name=t.rule_name,
                   split_execution_id=t.split_execution_id, split_reference=t.split_reference,
                   transfer_id=t.transfer_id, incoming_payment_id=t.incoming_payment_id,
                   completed_at=t.completed_at)


class TransactionPage(BaseModel):
    items: list[TransactionResponse]
    next_cursor: str | None
    limit: int


class ReceiptResponse(BaseModel):
    receipt_number: str
    issued_at: datetime
    customer_name: str
    transaction: TransactionDetailResponse


class StatementLineResponse(BaseModel):
    entry_id: uuid.UUID
    at: datetime
    type: str
    description: str
    reference: str
    credit: MoneyResponse
    debit: MoneyResponse
    balance: MoneyResponse


class StatementSectionResponse(BaseModel):
    account: str
    wallet_id: uuid.UUID | None
    name: str
    opening: MoneyResponse
    credits: MoneyResponse
    debits: MoneyResponse
    closing: MoneyResponse
    reconciles: bool
    lines: list[StatementLineResponse]


class StatementResponse(BaseModel):
    currency: str
    from_date: date
    to_date: date
    timezone: str
    generated_at: datetime
    sections: list[StatementSectionResponse]

    @classmethod
    def of(cls, s: Statement) -> "StatementResponse":
        from app.domain.money import Money

        def m(amount: int) -> MoneyResponse:
            return MoneyResponse.of(Money(amount, s.currency))

        def section(x: Section) -> StatementSectionResponse:
            return StatementSectionResponse(
                account=x.account, wallet_id=x.wallet_id, name=x.name, opening=m(x.opening), credits=m(x.credits),
                debits=m(x.debits), closing=m(x.closing), reconciles=x.reconciles,
                lines=[StatementLineResponse(entry_id=line.entry_id, at=line.at, type=line.type,
                                             description=line.description, reference=line.reference,
                                             credit=m(line.credit), debit=m(line.debit), balance=m(line.balance))
                       for line in x.lines])

        return cls(currency=s.currency, from_date=s.start, to_date=s.end, timezone=s.user.timezone,
                   generated_at=s.generated_at, sections=[section(x) for x in s.sections])
