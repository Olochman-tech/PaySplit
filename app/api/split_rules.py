from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.schemas.split_rule import AllocationPreviewRequest, AllocationPreviewResponse
from app.services.split_rule_service import preview_user_allocations

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.schemas.split_rule import (
    SplitRuleCreate,
    SplitRuleResponse,
    SplitRuleUpdate,
    SplitRuleStatusUpdate
)
from app.services.split_rule_service import (
    create_split_rule,
    get_user_split_rules,
    update_split_rule,
    update_split_rule_status
)


router = APIRouter(
    prefix="/api/v1/split-rules",
    tags=["Split Rules"]
)


def require_regular_user(current_user):
    if current_user.role != "user":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action is only available to regular users"
        )


@router.post(
    "",
    response_model=SplitRuleResponse,
    status_code=status.HTTP_201_CREATED
)
def create_rule(
    rule_data: SplitRuleCreate,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    require_regular_user(current_user)

    try:
        return create_split_rule(db, current_user.id, rule_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("", response_model=list[SplitRuleResponse])
def list_rules(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    require_regular_user(current_user)
    return get_user_split_rules(db, current_user.id)


@router.patch("/{rule_id}", response_model=SplitRuleResponse)
def edit_rule(
    rule_id: UUID,
    update_data: SplitRuleUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    require_regular_user(current_user)

    try:
        return update_split_rule(
            db, current_user.id, rule_id, update_data
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/{rule_id}/status", response_model=SplitRuleResponse)
def change_rule_status(
    rule_id: UUID,
    status_data: SplitRuleStatusUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    require_regular_user(current_user)

    try:
        return update_split_rule_status(
            db, current_user.id, rule_id, status_data.status
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/preview", response_model=AllocationPreviewResponse)
def preview_rules(
    request: AllocationPreviewRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    require_regular_user(current_user)
    try:
        return preview_user_allocations(db, current_user.id, request.salary_kobo)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
