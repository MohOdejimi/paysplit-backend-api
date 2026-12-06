import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Header, Response

from app.api.schemas.common import Page, PageNumber, PageSize
from app.api.schemas.rules import SplitPreviewResponse
from app.api.schemas.splits import SplitDetailResponse, SplitResponse
from app.core.deps import CurrentUser, DbSession, KycApprovedUser, Payments, SessionFactory
from app.db.models import ExecutionStatus, SplitTrigger
from app.services import rule_service, split_service, transfer_service

router = APIRouter(prefix="/splits", tags=["splits"])

IdempotencyHeader = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_\-]{8,64}$",
                                          description="Reuse the key to safely retry the same run")]


@router.post("/run-now/preview", response_model=SplitPreviewResponse)
def run_now_preview(user: CurrentUser, db: DbSession):
    """What run-now would do with your unallocated salary right now. Nothing moves."""
    plan = split_service.preview_now(db, user)
    return SplitPreviewResponse.of(plan, split_service.DEFAULT_CURRENCY, rule_service.active_percentage_bps(db, user))


@router.post("/run-now", response_model=SplitDetailResponse, status_code=201)
def run_now(user: KycApprovedUser, db: DbSession, response: Response, idempotency_key: IdempotencyHeader,
            background: BackgroundTasks, factory: SessionFactory, payments: Payments):
    """Runs your active rules over unallocated salary. Repeating a key returns the original run with 200."""
    execution, created = split_service.run_now(db, user, idempotency_key)
    if created:
        transfer_service.schedule(background, factory, payments, execution)
    else:
        response.status_code = 200
    return SplitDetailResponse.of(split_service.get(db, user, execution.id))


@router.get("", response_model=Page[SplitResponse])
def list_splits(user: CurrentUser, db: DbSession, status: ExecutionStatus | None = None,
                trigger: SplitTrigger | None = None, page: PageNumber = 1, page_size: PageSize = 20):
    rows, total = split_service.list_executions(db, user, status, trigger, page, page_size)
    return Page(items=[SplitResponse.of(e) for e in rows], total=total, page=page, page_size=page_size)


@router.get("/{split_id}", response_model=SplitDetailResponse)
def get_split(split_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return SplitDetailResponse.of(split_service.get(db, user, split_id))
