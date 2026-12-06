from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response

from app.api.schemas.transactions import StatementResponse
from app.core.deps import CurrentUser, DbSession
from app.core.errors import AppError
from app.domain.money import CurrencyError, normalize_currency
from app.services import pdf_service, statement_service

router = APIRouter(prefix="/statements", tags=["transactions"])


@router.get("", response_model=StatementResponse,
            responses={200: {"content": {"text/csv": {}, "application/pdf": {}}}})
def get_statement(user: CurrentUser, db: DbSession, from_: Annotated[date | None, Query(alias="from")] = None,
                  to: date | None = None, currency: Annotated[str, Query(min_length=3, max_length=3)] = "NGN",
                  format: Literal["json", "csv", "pdf"] = "json"):
    """Salary account and each wallet over the range (default: this month so far, in your timezone).
    For every section, opening + credits - debits = closing."""
    try:
        currency = normalize_currency(currency)
    except CurrencyError as exc:
        raise AppError(422, "UNSUPPORTED_CURRENCY", str(exc)) from exc
    start, end = statement_service.date_range(user, from_, to)
    statement = statement_service.build(db, user, start, end, currency)
    name = f"paysplit-statement-{start.isoformat()}-{end.isoformat()}"
    if format == "csv":
        return Response(statement_service.to_csv(statement), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
    if format == "pdf":
        return Response(pdf_service.statement(statement), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'})
    return StatementResponse.of(statement)
