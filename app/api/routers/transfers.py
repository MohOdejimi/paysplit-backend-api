import uuid

from fastapi import APIRouter

from app.api.schemas.common import Page, PageNumber, PageSize
from app.api.schemas.transfers import TransferDetailResponse, TransferResponse
from app.core.deps import CurrentUser, DbSession
from app.db.models import TransferStatus
from app.services import transfer_service

router = APIRouter(prefix="/transfers", tags=["transfers"])


@router.get("", response_model=Page[TransferResponse])
def list_transfers(user: CurrentUser, db: DbSession, status: TransferStatus | None = None, page: PageNumber = 1,
                   page_size: PageSize = 20):
    rows, total = transfer_service.list_transfers(db, user, status, page, page_size)
    return Page(items=[TransferResponse.of(t) for t in rows], total=total, page=page, page_size=page_size)


@router.get("/{transfer_id}", response_model=TransferDetailResponse)
def get_transfer(transfer_id: uuid.UUID, user: CurrentUser, db: DbSession):
    """A payout to a beneficiary, with every provider attempt."""
    return TransferDetailResponse.of(transfer_service.get(db, user, transfer_id))
