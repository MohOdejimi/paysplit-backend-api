import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response

from app.api.schemas.transactions import (
    ReceiptResponse,
    TransactionDetailResponse,
    TransactionPage,
    TransactionResponse,
)
from app.core.deps import CurrentUser, DbSession
from app.db.base import utcnow
from app.db.models import TransferStatus
from app.services import pdf_service, transaction_service
from app.services.transaction_service import TYPES, Filters

router = APIRouter(prefix="/transactions", tags=["transactions"])

TxnType = Literal[tuple(t.value for t in TYPES)]  # type: ignore[valid-type]
TxnStatus = Literal[tuple(s.value for s in TransferStatus)]  # type: ignore[valid-type]


@router.get("", response_model=TransactionPage)
def list_transactions(
    user: CurrentUser, db: DbSession, type: TxnType | None = None, status: TxnStatus | None = None,
    wallet_id: uuid.UUID | None = None, beneficiary_id: uuid.UUID | None = None,
    from_: Annotated[date | None, Query(alias="from")] = None, to: date | None = None,
    q: Annotated[str | None, Query(min_length=2, max_length=60)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None, limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> TransactionPage:
    """Newest first. Dates are inclusive days in your timezone. Pass `next_cursor` back as `cursor` for more."""
    start, end = transaction_service.local_bounds(user, from_, to)
    filters = Filters(type=type, status=status, wallet_id=wallet_id, beneficiary_id=beneficiary_id, start=start,
                      end=end, q=q)
    txns, next_cursor = transaction_service.list_transactions(db, user, filters, cursor, limit)
    return TransactionPage(items=[TransactionResponse.of(t) for t in txns], next_cursor=next_cursor, limit=limit)


@router.get("/{transaction_id}", response_model=TransactionDetailResponse)
def get_transaction(transaction_id: uuid.UUID, user: CurrentUser, db: DbSession) -> TransactionDetailResponse:
    return TransactionDetailResponse.of(transaction_service.get(db, user, transaction_id))


@router.get("/{transaction_id}/receipt", response_model=ReceiptResponse,
            responses={200: {"content": {"application/pdf": {}}}})
def get_receipt(transaction_id: uuid.UUID, user: CurrentUser, db: DbSession,
                format: Literal["json", "pdf"] = "json"):
    t = transaction_service.get(db, user, transaction_id)
    number = f"PSR-{t.id.hex[:12].upper()}"
    if format == "pdf":
        return Response(pdf_service.receipt(user, t, number), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{number}.pdf"'})
    return ReceiptResponse(receipt_number=number, issued_at=utcnow(), customer_name=f"{user.first_name} {user.last_name}",
                           transaction=TransactionDetailResponse.of(t))
