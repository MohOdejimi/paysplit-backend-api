"""Pure split planning: no I/O, so every rule-ordering and rounding case is unit-testable."""
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

BPS_PER_WHOLE = 10_000


class Method(StrEnum):
    FIXED = "fixed"
    PERCENTAGE = "percentage"


class ItemStatus(StrEnum):
    ALLOCATED = "allocated"
    SKIPPED = "skipped"


class SkipReason(StrEnum):
    INSUFFICIENT_FUNDS = "insufficient_funds"
    AMOUNT_TOO_SMALL = "amount_too_small"


@dataclass(frozen=True)
class RuleSpec:
    id: uuid.UUID
    name: str
    destination_type: str
    destination_id: uuid.UUID
    method: Method
    value: int  # kobo for FIXED, basis points for PERCENTAGE
    priority: int
    created_at: datetime


@dataclass(frozen=True)
class PlannedItem:
    rule: RuleSpec
    requested: int
    allocated: int
    status: ItemStatus
    reason: SkipReason | None
    available_before: int


@dataclass(frozen=True)
class SplitPlan:
    salary_amount: int
    available_amount: int
    items: list[PlannedItem]
    total_allocated: int
    remaining: int


def requested_amount(rule: RuleSpec, salary_amount: int) -> int:
    if rule.method == Method.FIXED:
        return rule.value
    # Percent of the original salary, floored to the minor unit so the total never exceeds the salary.
    return salary_amount * rule.value // BPS_PER_WHOLE


def order(rules: list[RuleSpec]) -> list[RuleSpec]:
    return sorted(rules, key=lambda r: (r.priority, r.created_at, str(r.id)))


def plan_split(salary_amount: int, available_amount: int, rules: list[RuleSpec]) -> SplitPlan:
    if salary_amount < 0 or available_amount < 0:
        raise ValueError("Amounts must not be negative")
    remaining = available_amount
    items: list[PlannedItem] = []
    for rule in order(rules):
        requested = requested_amount(rule, salary_amount)
        if requested <= 0:
            items.append(PlannedItem(rule, requested, 0, ItemStatus.SKIPPED, SkipReason.AMOUNT_TOO_SMALL, remaining))
        elif requested > remaining:
            # No partial fulfilment: skip and let lower-priority rules try what's left.
            items.append(PlannedItem(rule, requested, 0, ItemStatus.SKIPPED, SkipReason.INSUFFICIENT_FUNDS,
                                     remaining))
        else:
            items.append(PlannedItem(rule, requested, requested, ItemStatus.ALLOCATED, None, remaining))
            remaining -= requested
    return SplitPlan(salary_amount, available_amount, items, available_amount - remaining, remaining)
