import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from app.domain.money import Money


class AccountType(StrEnum):
    SALARY = "salary"
    WALLET = "wallet"
    BENEFICIARY_PAYABLE = "beneficiary_payable"
    PROVIDER_CLEARING = "provider_clearing"
    EXTERNAL_WORLD = "external_world"
    FEES = "fees"


# Funds a user holds; the balance must never go negative.
USER_ACCOUNT_TYPES = frozenset({AccountType.SALARY, AccountType.WALLET, AccountType.BENEFICIARY_PAYABLE})
SYSTEM_ACCOUNT_TYPES = frozenset({AccountType.PROVIDER_CLEARING, AccountType.EXTERNAL_WORLD, AccountType.FEES})
NON_NEGATIVE_TYPES = USER_ACCOUNT_TYPES | {AccountType.FEES}


class EntryType(StrEnum):
    SALARY_RECEIVED = "salary_received"
    WALLET_ALLOCATION = "wallet_allocation"
    BENEFICIARY_TRANSFER = "beneficiary_transfer"
    TRANSFER_SETTLEMENT = "transfer_settlement"
    TRANSFER_REVERSAL = "transfer_reversal"
    WALLET_TO_SALARY = "wallet_to_salary"
    REVERSAL = "reversal"


class LedgerError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Line:
    """One side of an entry: a positive amount adds to the account's balance, a negative one removes from it."""

    account_id: uuid.UUID
    money: Money


def validate_lines(lines: Iterable[Line]) -> list[Line]:
    """An entry needs two or more non-zero lines that sum to zero in every currency."""
    lines = list(lines)
    if len(lines) < 2:
        raise LedgerError("An entry needs at least two postings")
    totals: dict[str, int] = defaultdict(int)
    for line in lines:
        if line.money.amount == 0:
            raise LedgerError("Postings cannot be zero")
        totals[line.money.currency] += line.money.amount
    unbalanced = {currency: total for currency, total in totals.items() if total != 0}
    if unbalanced:
        raise LedgerError(f"Entry does not balance: {unbalanced}")
    return lines


def transfer(source: uuid.UUID, destination: uuid.UUID, money: Money) -> list[Line]:
    """Move a positive amount from one account to another."""
    if money.amount <= 0:
        raise LedgerError("Amount must be positive")
    if source == destination:
        raise LedgerError("Source and destination must differ")
    return [Line(source, -money), Line(destination, money)]


def reversal_of(lines: Iterable[Line]) -> list[Line]:
    return [Line(line.account_id, -line.money) for line in lines]
