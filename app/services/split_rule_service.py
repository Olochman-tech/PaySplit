from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.beneficiary import Beneficiary
from app.models.kyc import KYC
from app.models.split_rule import SplitRule
from app.models.wallet import Wallet
from app.services.allocation_engine import evaluate_allocations


def create_split_rule(db: Session, user_id, rule_data):
    destination_model = (
        Wallet if rule_data.destination_type.value == "wallet"
        else Beneficiary
    )

    destination = db.get(destination_model, rule_data.destination_id)

    if destination is None or destination.user_id != user_id:
        raise ValueError("Destination not found or not owned by user")

    existing = db.scalar(
        select(SplitRule).where(
            SplitRule.user_id == user_id,
            SplitRule.destination_type == rule_data.destination_type.value,
            SplitRule.destination_id == rule_data.destination_id
        )
    )

    if existing:
        raise ValueError("A split rule already exists for this destination")

    rule = SplitRule(
        user_id=user_id,
        destination_type=rule_data.destination_type.value,
        destination_id=rule_data.destination_id,
        allocation_type=rule_data.allocation_type.value,
        value=rule_data.value,
        priority=rule_data.priority,
        status="draft"
    )

    db.add(rule)
    db.commit()
    db.refresh(rule)

    return rule


def get_user_split_rules(db: Session, user_id):
    return db.scalars(
        select(SplitRule)
        .where(
            SplitRule.user_id == user_id,
            SplitRule.status != "deleted"
        )
        .order_by(SplitRule.priority, SplitRule.created_at)
    ).all()


def update_split_rule(db: Session, user_id, rule_id, update_data):
    rule = db.scalar(
        select(SplitRule).where(
            SplitRule.id == rule_id,
            SplitRule.user_id == user_id,
            SplitRule.status != "deleted"
        )
    )

    if rule is None:
        raise ValueError("Split rule not found")

    changes = update_data.model_dump(exclude_unset=True)

    new_type = changes.get("allocation_type", rule.allocation_type)
    new_value = changes.get("value", rule.value)

    if hasattr(new_type, "value"):
        new_type = new_type.value

    if new_type == "percentage" and new_value > 100:
        raise ValueError("Percentage value cannot exceed 100")

    if "allocation_type" in changes and changes["allocation_type"] is not None:
        changes["allocation_type"] = new_type

    for field, value in changes.items():
        if value is not None:
            setattr(rule, field, value)

    db.commit()
    db.refresh(rule)

    return rule


def update_split_rule_status(db: Session, user_id, rule_id, new_status):
    rule = db.scalar(
        select(SplitRule).where(
            SplitRule.id == rule_id,
            SplitRule.user_id == user_id,
            SplitRule.status != "deleted"
        )
    )

    if rule is None:
        raise ValueError("Split rule not found")

    status_value = new_status.value

    if status_value == "active":
        kyc = db.scalar(
            select(KYC).where(KYC.user_id == user_id)
        )

        if kyc is None or kyc.status != "approved":
            raise ValueError(
                "KYC approval is required before activating split rules"
            )

    if status_value in ("deleted", "active", "paused", "draft"):
        rule.status = status_value
    else:
        raise ValueError("Invalid split rule status")

    db.commit()
    db.refresh(rule)

    return rule


def preview_user_allocations(db: Session, user_id, salary_kobo: int):
    rules = db.scalars(
        select(SplitRule)
        .where(SplitRule.user_id == user_id, SplitRule.status == "active")
        .order_by(SplitRule.priority, SplitRule.created_at, SplitRule.id)
    ).all()
    for rule in rules:
        model = {"wallet": Wallet, "beneficiary": Beneficiary}.get(rule.destination_type)
        if model is None:
            raise ValueError("An active split rule has an unsupported destination type.")
        destination = db.scalar(select(model).where(
            model.id == rule.destination_id,
            model.user_id == user_id,
        ))
        if destination is None:
            raise ValueError("An active split rule has a missing or foreign destination.")
    return evaluate_allocations(salary_kobo, rules)
