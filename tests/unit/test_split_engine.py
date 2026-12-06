import uuid
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.split_engine import ItemStatus, Method, RuleSpec, SkipReason, plan_split

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
NAIRA = 100


def rule(name, method, value, priority=5, minutes=0):
    return RuleSpec(uuid.uuid4(), name, "wallet", uuid.uuid4(), Method(method), value, priority,
                    T0 + timedelta(minutes=minutes))


def test_brief_example_600k():
    rules = [rule("Savings", "percentage", 1000, 1), rule("Rent", "fixed", 100_000 * NAIRA, 2),
             rule("Mum", "fixed", 50_000 * NAIRA, 3), rule("Japa", "fixed", 200_000 * NAIRA, 4)]
    plan = plan_split(600_000 * NAIRA, 600_000 * NAIRA, rules)
    assert [i.allocated for i in plan.items] == [60_000 * NAIRA, 100_000 * NAIRA, 50_000 * NAIRA, 200_000 * NAIRA]
    assert plan.total_allocated == 410_000 * NAIRA and plan.remaining == 190_000 * NAIRA


def test_insufficient_funds_skips_and_continues():
    rules = [rule("Big", "fixed", 500, 1), rule("Too big", "fixed", 600, 2), rule("Small", "fixed", 400, 3)]
    plan = plan_split(1000, 1000, rules)
    assert [(i.rule.name, i.status, i.allocated) for i in plan.items] == [
        ("Big", ItemStatus.ALLOCATED, 500), ("Too big", ItemStatus.SKIPPED, 0), ("Small", ItemStatus.ALLOCATED, 400)]
    skipped = plan.items[1]
    assert skipped.reason == SkipReason.INSUFFICIENT_FUNDS and skipped.requested == 600
    assert skipped.available_before == 500 and plan.remaining == 100


def test_equal_priority_runs_oldest_first():
    newer, older = rule("Newer", "fixed", 700, 1, minutes=5), rule("Older", "fixed", 700, 1, minutes=1)
    plan = plan_split(1000, 1000, [newer, older])
    assert [(i.rule.name, i.status) for i in plan.items] == [("Older", "allocated"), ("Newer", "skipped")]


def test_percentage_base_is_original_salary_and_floors():
    rules = [rule("A", "percentage", 3333, 1), rule("B", "percentage", 3333, 2), rule("C", "percentage", 3333, 3)]
    plan = plan_split(100_001, 100_001, rules)
    assert [i.allocated for i in plan.items] == [33_330, 33_330, 33_330]
    assert plan.remaining == 100_001 - 99_990


def test_percent_uses_salary_not_available():
    plan = plan_split(1000, 300, [rule("Half", "percentage", 5000)])
    assert plan.items[0].status == ItemStatus.SKIPPED and plan.items[0].requested == 500


def test_tiny_salary_amount_too_small():
    plan = plan_split(5, 5, [rule("1%", "percentage", 100)])
    assert plan.items[0].reason == SkipReason.AMOUNT_TOO_SMALL and plan.remaining == 5


def test_negative_amounts_rejected():
    with pytest.raises(ValueError):
        plan_split(-1, 0, [])


rule_strategy = st.builds(
    lambda m, v, p, minutes: rule("r", m, v if m == "fixed" else min(v, 10_000) or 1, p, minutes),
    st.sampled_from(["fixed", "percentage"]), st.integers(1, 10**9), st.integers(1, 10), st.integers(0, 100))


@given(st.integers(0, 10**12), st.lists(rule_strategy, max_size=12))
def test_never_allocates_more_than_available(salary, rules):
    plan = plan_split(salary, salary, rules)
    assert 0 <= plan.remaining <= salary
    assert plan.total_allocated == sum(i.allocated for i in plan.items) == salary - plan.remaining
    assert all(i.allocated in (0, i.requested) for i in plan.items)
