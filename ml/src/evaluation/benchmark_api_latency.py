"""Benchmark FastAPI scoring endpoint latency (200+ requests) with honest DB checks."""

from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

import httpx
import numpy as np
import psutil

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _is_http_up(url: str) -> bool:
    try:
        with urlopen(url, timeout=2) as resp:
            return resp.status == 200
    except (URLError, TimeoutError, OSError):
        return False


def _start_mlflow_if_needed() -> subprocess.Popen | None:
    if _is_http_up("http://127.0.0.1:5000/health"):
        return None
    db_path = (PROJECT_ROOT / "mlflow.db").as_posix()
    art_path = (PROJECT_ROOT / "mlartifacts").as_posix()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "mlflow",
            "server",
            "--backend-store-uri",
            f"sqlite:///{db_path}",
            "--default-artifact-root",
            f"file:///{art_path}",
            "--host",
            "127.0.0.1",
            "--port",
            "5000",
        ],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if _is_http_up("http://127.0.0.1:5000/health"):
            return proc
        if proc.poll() is not None:
            raise RuntimeError("MLflow server exited prematurely.")
        time.sleep(0.5)
    proc.terminate()
    raise TimeoutError("Timed out starting MLflow server.")


def _make_payload(idx: int) -> dict:
    return {
        "transaction_id": f"BENCH-{idx:06d}-{int(time.time() * 1000)}",
        "customer_id": f"C{1000 + (idx % 20)}",
        "amount": 1500.0 + float(idx % 500),
        "merchant_category": "GROCERY",
        "device_id": "D101",
        "location": "Mumbai",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "payment_method": "UPI",
        "transaction_type": "TRANSFER",
        "oldbalance_org": 50000.0,
        "newbalance_orig": 48500.0,
        "oldbalance_dest": 10000.0,
        "newbalance_dest": 11500.0,
        "step": 10 + (idx % 24),
    }


def _print_latency_stats(label: str, latencies_ms: list[float]) -> None:
    arr = np.array(latencies_ms, dtype=np.float64)
    print(f"{label} (n={len(arr)} requests):")
    print(f"  min_ms : {arr.min():.4f}")
    print(f"  mean_ms: {arr.mean():.4f}")
    print(f"  p50_ms : {np.percentile(arr, 50):.4f}")
    print(f"  p95_ms : {np.percentile(arr, 95):.4f}")
    print(f"  p99_ms : {np.percentile(arr, 99):.4f}")
    print(f"  max_ms : {arr.max():.4f}")


def main(n_requests: int = 250) -> None:
    """Start uvicorn, probe live /api/v1/risk/score, and measure HTTP latency if runnable."""
    os.environ["MLFLOW_DISABLE_AGENT_HINT"] = "1"
    print("=== HARDWARE INFO ===")
    print(f"OS: {platform.platform()}")
    print(f"Python: {platform.python_version()}")
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            cpu_name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
        print(f"CPU: {cpu_name.strip()}")
    except OSError:
        pass
    print(f"CPU physical cores: {psutil.cpu_count(logical=False)}, logical: {psutil.cpu_count(logical=True)}")
    print(f"RAM GB: {round(psutil.virtual_memory().total / (1024 ** 3), 2)}")

    mlflow_proc = _start_mlflow_if_needed()
    port = _find_free_port()
    uvicorn_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if _is_http_up(f"{base_url}/health"):
                break
            if uvicorn_proc.poll() is not None:
                raise RuntimeError(f"uvicorn exited early with code {uvicorn_proc.returncode}")
            time.sleep(0.5)
        else:
            raise TimeoutError("Timed out waiting for uvicorn /health.")

        with httpx.Client(base_url=base_url, timeout=25.0) as client:
            # 1. Measure real HTTP in-memory ML scoring endpoint (no PostgreSQL I/O)
            print("\n=== REAL HTTP IN-MEMORY ML SCORING (/api/v1/simulator/transactions, NO DB) ===")
            for _ in range(5):
                w = client.post("/api/v1/simulator/transactions", json={"scenario": "NORMAL"})
                if w.status_code != 200:
                    raise RuntimeError(f"Simulator warmup failed: {w.status_code} {w.text}")

            sim_latencies_ms: list[float] = []
            for i in range(n_requests):
                t0 = time.perf_counter()
                resp = client.post("/api/v1/simulator/transactions", json={"scenario": "NORMAL"})
                dt_ms = (time.perf_counter() - t0) * 1000.0
                if resp.status_code != 200:
                    raise RuntimeError(f"Simulator request {i} failed: {resp.status_code} {resp.text}")
                sim_latencies_ms.append(dt_ms)
            _print_latency_stats("HTTP /api/v1/simulator/transactions (ML model only, no Postgres)", sim_latencies_ms)

            # 2. Probe live PostgreSQL-backed scoring endpoint /api/v1/risk/score
            print("\n=== LIVE /api/v1/risk/score PROBE (WITH POSTGRESQL PERSISTENCE) ===")
            try:
                probe = client.post("/api/v1/risk/score", json=_make_payload(0))
                print(f"HTTP status: {probe.status_code}, body: {probe.text[:300]}")
                probe_ok = probe.status_code == 200
            except httpx.HTTPError as exc:
                print(f"Probe failed with {type(exc).__name__}: {exc}")
                probe_ok = False

            if probe_ok:
                latencies_ms: list[float] = []
                for i in range(1, n_requests + 1):
                    t0 = time.perf_counter()
                    resp = client.post("/api/v1/risk/score", json=_make_payload(i))
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    if resp.status_code != 200:
                        raise RuntimeError(f"Request {i} failed: {resp.status_code} {resp.text}")
                    latencies_ms.append(dt_ms)
                _print_latency_stats("LIVE /api/v1/risk/score", latencies_ms)
            else:
                print("LIVE_RISK_SCORE_LATENCY: NOT MEASURED (live PostgreSQL persistence unavailable)")
    finally:
        uvicorn_proc.terminate()
        try:
            uvicorn_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            uvicorn_proc.kill()
        if mlflow_proc is not None:
            mlflow_proc.terminate()
            try:
                mlflow_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                mlflow_proc.kill()


if __name__ == "__main__":
    main()
