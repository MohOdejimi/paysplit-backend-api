import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.api.schemas.common import Page, PageNumber, PageSize
from app.api.schemas.rules import (
    SplitPreviewResponse,
    SplitRuleCreateRequest,
    SplitRuleResponse,
    SplitRuleUpdateRequest,
)
from app.core.deps import Client, CurrentUser, DbSession, KycApprovedUser, VerifiedUser, require_kyc_approved
from app.db.models import RuleStatus
from app.services import rule_service

router = APIRouter(prefix="/split-rules", tags=["split rules"])


def _out(db, rule) -> SplitRuleResponse:
    return SplitRuleResponse.build(rule, rule_service.destination_label(db, rule))


@router.post("", response_model=SplitRuleResponse, status_code=201)
def create_rule(body: SplitRuleCreateRequest, user: VerifiedUser, db: DbSession, client: Client):
    """Creates a draft rule (or an active one with `activate: true`). One rule per wallet/beneficiary."""
    if body.activate:
        require_kyc_approved(user, db)
    return _out(db, rule_service.create(db, user, body.model_dump(), client))


@router.get("", response_model=Page[SplitRuleResponse])
def list_rules(user: CurrentUser, db: DbSession, status: RuleStatus | None = None, page: PageNumber = 1,
               page_size: PageSize = 50):
    rules, total = rule_service.list_rules(db, user, status, page, page_size)
    return Page(items=[_out(db, r) for r in rules], total=total, page=page, page_size=page_size)


@router.get("/preview", response_model=SplitPreviewResponse)
def preview(user: CurrentUser, db: DbSession,
            amount: Annotated[int, Query(gt=0, le=10_000_000_000, description="Salary in kobo")]):
    """Dry run of the split engine over your active rules. Nothing moves."""
    plan = rule_service.preview(db, user, amount)
    return SplitPreviewResponse.of(plan, "NGN", rule_service.active_percentage_bps(db, user))


@router.get("/{rule_id}", response_model=SplitRuleResponse)
def get_rule(rule_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return _out(db, rule_service.get(db, user, rule_id))


@router.patch("/{rule_id}", response_model=SplitRuleResponse)
def update_rule(rule_id: uuid.UUID, body: SplitRuleUpdateRequest, user: VerifiedUser, db: DbSession,
                client: Client):
    rule = rule_service.get(db, user, rule_id)
    return _out(db, rule_service.update(db, user, rule, body.model_dump(exclude_unset=True), client))


@router.delete("/{rule_id}", status_code=204)
def delete_rule(rule_id: uuid.UUID, user: VerifiedUser, db: DbSession, client: Client) -> Response:
    rule_service.delete(db, user, rule_service.get(db, user, rule_id), client)
    return Response(status_code=204)


@router.post("/{rule_id}/activate", response_model=SplitRuleResponse)
def activate_rule(rule_id: uuid.UUID, user: KycApprovedUser, db: DbSession, client: Client):
    return _out(db, rule_service.transition(db, user, rule_service.get(db, user, rule_id), "activate", client))


@router.post("/{rule_id}/pause", response_model=SplitRuleResponse)
def pause_rule(rule_id: uuid.UUID, user: VerifiedUser, db: DbSession, client: Client):
    return _out(db, rule_service.transition(db, user, rule_service.get(db, user, rule_id), "pause", client))


@router.post("/{rule_id}/resume", response_model=SplitRuleResponse)
def resume_rule(rule_id: uuid.UUID, user: KycApprovedUser, db: DbSession, client: Client):
    return _out(db, rule_service.transition(db, user, rule_service.get(db, user, rule_id), "resume", client))
