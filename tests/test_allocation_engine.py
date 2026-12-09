from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.services.allocation_engine import evaluate_allocations


def make_rule(
    allocation_type="fixed",
    value=1000,
    priority=5,
    status="active",
    created_at=None
):
    return {
        "id": uuid4(),
        "destination_type": "wallet",
        "destination_id": uuid4(),
        "allocation_type": allocation_type,
        "value": value,
        "priority": priority,
        "status": status,
        "created_at": created_at or datetime.now(timezone.utc)
    }


def test_fixed_allocations_reduce_remaining_balance():
    rules = [
        make_rule(value=3000, priority=1),
        make_rule(value=2000, priority=2)
    ]

    result = evaluate_allocations(10000, rules)

    assert result["total_allocated_kobo"] == 5000
    assert result["remaining_kobo"] == 5000
    assert [item["allocated_kobo"] for item in result["allocations"]] == [
        3000, 2000
    ]


def test_percentage_is_calculated_from_original_salary():
    rules = [
        make_rule("percentage", 20, priority=1),
        make_rule("percentage", 30, priority=2)
    ]

    result = evaluate_allocations(10000, rules)

    assert [item["requested_kobo"] for item in result["allocations"]] == [
        2000, 3000
    ]
    assert result["total_allocated_kobo"] == 5000


def test_insufficient_fixed_allocation_is_skipped_and_later_rule_continues():
    rules = [
        make_rule(value=8000, priority=1),
        make_rule(value=4000, priority=2),
        make_rule(value=1000, priority=3)
    ]

    result = evaluate_allocations(10000, rules)

    assert [item["status"] for item in result["allocations"]] == [
        "allocated", "skipped", "allocated"
    ]
    assert result["total_allocated_kobo"] == 9000
    assert result["remaining_kobo"] == 1000


def test_inactive_rules_are_ignored():
    rules = [
        make_rule(value=2000, status="active"),
        make_rule(value=3000, status="paused"),
        make_rule(value=4000, status="draft")
    ]

    result = evaluate_allocations(10000, rules)

    assert len(result["allocations"]) == 1
    assert result["total_allocated_kobo"] == 2000


def test_rules_are_processed_by_priority():
    first = make_rule(value=3000, priority=2)
    second = make_rule(value=1000, priority=1)

    result = evaluate_allocations(10000, [first, second])

    assert result["allocations"][0]["rule_id"] == str(second["id"])
    assert result["allocations"][1]["rule_id"] == str(first["id"])


def test_salary_cannot_be_negative():
    with pytest.raises(ValueError):
        evaluate_allocations(-100, [])


def test_percentage_cannot_exceed_100():
    with pytest.raises(ValueError):
        evaluate_allocations(10000, [make_rule("percentage", 101)])
