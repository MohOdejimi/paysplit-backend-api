from pydantic import BaseModel


class BalanceMismatch(BaseModel):
    account: str
    currency: str
    cached: int
    derived: int


class LedgerIntegrityResponse(BaseModel):
    ok: bool
    accounts_checked: int
    entries_checked: int
    balance_mismatches: list[BalanceMismatch]
    unbalanced_entries: list[str]
    totals_by_currency: dict[str, int]
