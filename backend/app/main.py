import asyncio
from contextlib import asynccontextmanager
import logging
import os
import sys

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool

from backend.app.core.config import get_settings
from backend.app.api.transactions import router as transactions_router
from backend.app.api.risk import router as risk_router
from backend.app.api.simulator import router as simulator_router
from backend.app.services.kafka_producer_service import (
    KafkaProducerState,
    get_kafka_producer_service,
)
from backend.app.services.mlflow_manager import ensure_mlflow_running
from simulator.model_scoring import load_production_model
from backend.app.api.alerts import router as alerts_router
from backend.app.api.customers import router as customers_router
from backend.app.api.investigations import router as investigations_router
from backend.app.api.dashboard import router as dashboard_router
from backend.app.api.websocket import router as websocket_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start MLflow, optional Kafka producer, and load the production model during startup."""

    print("Initializing BankGuard...")

    # Start MLflow if it is not already running and not in test execution.
    if "pytest" not in sys.modules and not os.getenv("TESTING"):
        ensure_mlflow_running()

        # Load the production model once.
        print("Loading production fraud detection model...")
        model = load_production_model()
        app.state.fraud_model = model

    settings = get_settings()
    producer_provider = app.dependency_overrides.get(
        get_kafka_producer_service,
        get_kafka_producer_service,
    )
    producer_service = producer_provider()
    if settings.kafka_enabled:
        try:
            await run_in_threadpool(producer_service.startup)
        except Exception as exc:
            logger.warning(
                "Kafka producer startup failed during application lifespan (continuing fail-open): %s",
                exc,
            )

    print("BankGuard is ready.")

    yield

    print("BankGuard application shutting down.")
    try:
        shutdown_provider = app.dependency_overrides.get(
            get_kafka_producer_service,
            get_kafka_producer_service,
        )
        shutdown_service = shutdown_provider()
        shutdown_settings = get_settings()
        if (
            shutdown_settings.kafka_enabled
            or shutdown_service.state != KafkaProducerState.UNINITIALIZED
        ):
            await run_in_threadpool(shutdown_service.shutdown)
    except Exception:
        logger.exception("Error while shutting down Kafka producer service.")

    try:
        from backend.app.services.simulator_service import streamer
        if streamer.is_running:
            streamer.stop()
        if streamer._task and not streamer._task.done():
            try:
                await asyncio.wait_for(asyncio.shield(streamer._task), timeout=2.0)
            except Exception:
                pass
    except Exception:
        pass


app = FastAPI(
    title="BankGuard API",
    description="Fraud detection and transaction risk management platform",
    version="0.1.0",
    lifespan=lifespan,
)

# Configure development CORS for the React frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(risk_router)
app.include_router(simulator_router)
app.include_router(transactions_router)
app.include_router(alerts_router)
app.include_router(investigations_router)
app.include_router(customers_router)
app.include_router(dashboard_router)
app.include_router(websocket_router)


@app.get("/")
def root():
    return {
        "application": "BankGuard",
        "status": "running",
        "version": "0.1.0",
    }


@app.get("/health")
def health_check():
    return {"status": "healthy"}
