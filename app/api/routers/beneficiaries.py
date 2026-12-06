import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.api.schemas.beneficiaries import (
    BankResponse,
    BeneficiaryCreateRequest,
    BeneficiaryDetailResponse,
    BeneficiaryResponse,
    BeneficiaryUpdateRequest,
    ResolveRequest,
    ResolveResponse,
)
from app.api.schemas.common import Page, PageNumber, PageSize
from app.core.deps import Client, CurrentUser, DbSession, KycApprovedUser, Payments
from app.core.rate_limit import MINUTE, limiter
from app.db.models import BeneficiaryCategory
from app.api.schemas.rules import SplitRuleBrief
from app.core.errors import AppError
from app.db.models import DestinationType
from app.services import beneficiary_service, rule_service

router = APIRouter(tags=["beneficiaries"])


@router.get("/banks", response_model=list[BankResponse])
def list_banks(user: CurrentUser, payments: Payments):
    return [BankResponse(code=b.code, name=b.name) for b in beneficiary_service.banks(payments.for_country(user.country))]


@router.post("/beneficiaries/resolve", response_model=ResolveResponse)
def resolve_account(body: ResolveRequest, user: KycApprovedUser, payments: Payments):
    limiter.hit(f"resolve:user:{user.id}", 20, 10 * MINUTE)
    bank, resolved = beneficiary_service.resolve(payments, user, body.bank_code, body.account_number)
    return ResolveResponse(bank_code=bank.code, bank_name=bank.name, account_number=resolved.account_number,
                           account_name=resolved.account_name, name_verified=not resolved.simulated)


@router.post("/beneficiaries", response_model=BeneficiaryDetailResponse, status_code=201)
def create_beneficiary(body: BeneficiaryCreateRequest, user: KycApprovedUser, db: DbSession, client: Client,
                       payments: Payments):
    limiter.hit(f"resolve:user:{user.id}", 20, 10 * MINUTE)
    b = beneficiary_service.create(db, user, payments, body.bank_code, body.account_number, body.nickname,
                                   body.category, client)
    return BeneficiaryDetailResponse.of(b)


@router.get("/beneficiaries", response_model=Page[BeneficiaryResponse])
def list_beneficiaries(user: CurrentUser, db: DbSession, category: BeneficiaryCategory | None = None,
                       q: Annotated[str | None, Query(max_length=60)] = None, page: PageNumber = 1,
                       page_size: PageSize = 20):
    items, total = beneficiary_service.list_beneficiaries(db, user, category, q, page, page_size)
    return Page(items=[BeneficiaryResponse.of(b) for b in items], total=total, page=page, page_size=page_size)


@router.get("/beneficiaries/{beneficiary_id}", response_model=BeneficiaryDetailResponse)
def get_beneficiary(beneficiary_id: uuid.UUID, user: CurrentUser, db: DbSession):
    b = beneficiary_service.get(db, user, beneficiary_id)
    rule = rule_service.for_destination(db, user, DestinationType.BENEFICIARY, b.id)
    return BeneficiaryDetailResponse.of(b, linked_rule=SplitRuleBrief.of(rule))


@router.get("/beneficiaries/{beneficiary_id}/rule", response_model=SplitRuleBrief)
def beneficiary_rule(beneficiary_id: uuid.UUID, user: CurrentUser, db: DbSession):
    b = beneficiary_service.get(db, user, beneficiary_id)
    rule = rule_service.for_destination(db, user, DestinationType.BENEFICIARY, b.id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "This beneficiary has no split rule.")
    return SplitRuleBrief.of(rule)


@router.patch("/beneficiaries/{beneficiary_id}", response_model=BeneficiaryDetailResponse)
def update_beneficiary(beneficiary_id: uuid.UUID, body: BeneficiaryUpdateRequest, user: KycApprovedUser,
                       db: DbSession, client: Client, payments: Payments):
    b = beneficiary_service.get(db, user, beneficiary_id)
    changes = body.model_dump(exclude_unset=True)
    if {"bank_code", "account_number"} & changes.keys():
        limiter.hit(f"resolve:user:{user.id}", 20, 10 * MINUTE)
    b = beneficiary_service.update(db, user, payments, b, changes, client)
    rule = rule_service.for_destination(db, user, DestinationType.BENEFICIARY, b.id)
    return BeneficiaryDetailResponse.of(b, linked_rule=SplitRuleBrief.of(rule))


@router.delete("/beneficiaries/{beneficiary_id}", status_code=204)
def delete_beneficiary(beneficiary_id: uuid.UUID, user: KycApprovedUser, db: DbSession, client: Client) -> Response:
    beneficiary_service.delete(db, user, beneficiary_service.get(db, user, beneficiary_id), client)
    return Response(status_code=204)
