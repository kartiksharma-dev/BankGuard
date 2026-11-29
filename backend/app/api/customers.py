from collections.abc import Callable
import logging
from typing import TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.db.session import get_db
from backend.app.schemas.customer import (
    CustomerRiskListResponse,
    CustomerRiskProfileDetail,
)
from backend.app.services import customer_risk_service
from backend.app.services.customer_risk_service import (
    CustomerNotFoundError,
    CustomerValidationError,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/customers",
    tags=["Customers"],
)

_T = TypeVar("_T")


def _execute_service_call(
    db: Session,
    action: Callable[[], _T],
    *,
    fallback_error_detail: str,
) -> _T:
    """Execute a customer risk service call and translate domain or DB errors cleanly."""
    try:
        return action()
    except CustomerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CustomerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(fallback_error_detail)
        raise HTTPException(
            status_code=500,
            detail=fallback_error_detail,
        ) from exc


@router.get("", response_model=CustomerRiskListResponse)
def list_customers(
    search: str | None = Query(default=None, max_length=100),
    risk_level: str | None = Query(default=None, max_length=40),
    evidence_quality: str | None = Query(default=None, max_length=40),
    data_sufficiency: str | None = Query(default=None, max_length=40),
    confirmed_fraud_only: bool = Query(default=False),
    open_alerts_only: bool = Query(default=False),
    sort_by: str = Query(default="priority", max_length=40),
    sort_dir: str = Query(default="desc", max_length=10),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List customer risk profiles with filtering, sorting, and pagination."""
    return _execute_service_call(
        db,
        lambda: customer_risk_service.list_customer_risk_profiles(
            db,
            search=search,
            risk_level=risk_level,
            evidence_quality=evidence_quality,
            data_sufficiency=data_sufficiency,
            confirmed_fraud_only=confirmed_fraud_only,
            open_alerts_only=open_alerts_only,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=limit,
            offset=offset,
        ),
        fallback_error_detail="Unable to retrieve customer risk profiles.",
    )


@router.get("/{customer_id}", response_model=CustomerRiskProfileDetail)
def get_customer_profile(
    customer_id: str,
    transaction_limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Retrieve the complete risk profile and linked evidence for one customer."""
    return _execute_service_call(
        db,
        lambda: customer_risk_service.get_customer_risk_profile(
            db,
            customer_id,
            transaction_limit=transaction_limit,
        ),
        fallback_error_detail="Unable to retrieve customer risk profile.",
    )
