from datetime import datetime, timezone
import json
import logging
import math

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from backend.app.schemas.kafka import (
    TransactionIngestRequest,
    TransactionIngestResponse,
)
from backend.app.services.kafka_client import (
    KafkaClientError,
    KafkaDeliveryError,
    KafkaDeliveryTimeoutError,
    KafkaDependencyError,
)
from backend.app.services.kafka_producer_service import (
    KafkaDisabledError,
    KafkaProducerService,
    KafkaProducerStoppedError,
    get_kafka_producer_service,
)
from backend.app.services.risk_service import (
    broadcast_transaction_events,
    score_submitted_transaction,
)
from backend.app.services.websocket_manager import ws_manager
from simulator.schemas import Transaction

logger = logging.getLogger(__name__)


def _reject_non_finite_json_constant(token: str) -> None:
    raise ValueError(f"Non-finite JSON constant '{token}' is not allowed.")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite numeric value '{token}' is not allowed.")
    return value


class StrictJsonAPIRoute(APIRoute):
    """APIRoute enforcing RFC-8259 finite numeric JSON before FastAPI/Pydantic body parsing."""

    def get_route_handler(self):
        original_route_handler = super().get_route_handler()

        async def strict_json_route_handler(request: Request):
            raw_body = await request.body()
            if raw_body:
                try:
                    json.loads(
                        raw_body.decode("utf-8"),
                        parse_constant=_reject_non_finite_json_constant,
                        parse_float=_parse_finite_json_float,
                    )
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    return JSONResponse(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        content={
                            "detail": [
                                {
                                    "type": "value_error.json",
                                    "loc": ["body"],
                                    "msg": str(exc),
                                }
                            ]
                        },
                    )
            return await original_route_handler(request)

        return strict_json_route_handler


router = APIRouter(prefix="/api/v1/risk", tags=["Risk"])
ingest_router = APIRouter(route_class=StrictJsonAPIRoute)


@router.post("/score")
async def score_transaction_endpoint(transaction: Transaction):
    """
    Score a transaction submitted by an API client.
    Executes ML inference and database persistence, commits changes atomically,
    and broadcasts real-time WebSocket events.
    """
    try:
        result = await run_in_threadpool(score_submitted_transaction, transaction)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail="A required ML artifact could not be found.",
        ) from exc
    except Exception as exc:
        logger.exception("Transaction scoring failed")
        raise HTTPException(
            status_code=500,
            detail="Transaction scoring failed.",
        ) from exc

    # Broadcast WebSocket events on the event loop only after successful database commit
    await broadcast_transaction_events(result, transaction)

    return result


@ingest_router.post(
    "/ingest",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TransactionIngestResponse,
)
async def ingest_transaction_endpoint(
    payload: TransactionIngestRequest,
    producer_service: KafkaProducerService = Depends(get_kafka_producer_service),
) -> TransactionIngestResponse:
    """
    Validate and asynchronously enqueue a transaction event onto Kafka.

    Returns HTTP 202 only after confirmed broker delivery acknowledgement.
    """
    try:
        return await run_in_threadpool(producer_service.publish_transaction, payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except KafkaDisabledError as exc:
        logger.warning("Kafka ingestion request rejected while disabled: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Kafka transaction ingestion is disabled.",
        ) from exc
    except KafkaProducerStoppedError as exc:
        logger.warning("Kafka ingestion request rejected during/after shutdown: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Kafka producer service is shutting down or stopped.",
        ) from exc
    except KafkaDependencyError as exc:
        logger.error("Kafka client dependency unavailable for /ingest: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Kafka producer dependency is unavailable.",
        ) from exc
    except KafkaDeliveryTimeoutError as exc:
        logger.warning("Kafka broker acknowledgement timed out: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Timed out waiting for Kafka broker acknowledgement; delivery status is ambiguous. "
                "Retry safely with the same transaction_id."
            ),
        ) from exc
    except (KafkaDeliveryError, KafkaClientError) as exc:
        logger.warning("Kafka broker delivery failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Kafka broker delivery failed; retry safely with the same transaction_id.",
        ) from exc


router.include_router(ingest_router)
