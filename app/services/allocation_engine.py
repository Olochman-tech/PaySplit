from datetime import datetime
from typing import Any


def evaluate_allocations(
    salary_kobo: int,
    rules: list[Any]
) -> dict:
    if salary_kobo < 0:
        raise ValueError("Salary cannot be negative")

    active_rules = [
        rule for rule in rules
        if _get(rule, "status") == "active"
    ]

    active_rules.sort(
        key=lambda rule: (
            _get(rule, "priority"),
            _get(rule, "created_at") or datetime.min
        )
    )

    remaining_kobo = salary_kobo
    allocations = []

    for rule in active_rules:
        allocation_type = _get(rule, "allocation_type")
        value = _get(rule, "value")

        if value <= 0:
            raise ValueError("Rule value must be greater than zero")

        if allocation_type == "fixed":
            requested_kobo = value

        elif allocation_type == "percentage":
            if value > 100:
                raise ValueError("Percentage cannot exceed 100")

            requested_kobo = salary_kobo * value // 100

        else:
            raise ValueError("Unsupported allocation type")

        available_kobo = remaining_kobo

        if requested_kobo <= available_kobo:
            allocated_kobo = requested_kobo
            status = "allocated"
            remaining_kobo -= allocated_kobo
        else:
            allocated_kobo = 0
            status = "skipped"

        allocations.append({
            "rule_id": str(_get(rule, "id")),
            "destination_type": _get(rule, "destination_type"),
            "destination_id": str(_get(rule, "destination_id")),
            "allocation_type": allocation_type,
            "requested_kobo": requested_kobo,
            "available_kobo": available_kobo,
            "allocated_kobo": allocated_kobo,
            "status": status
        })

    return {
        "salary_kobo": salary_kobo,
        "total_allocated_kobo": salary_kobo - remaining_kobo,
        "remaining_kobo": remaining_kobo,
        "allocations": allocations
    }


def _get(rule: Any, key: str):
    if isinstance(rule, dict):
        return rule[key]
    return getattr(rule, key)
