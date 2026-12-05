"""Train, tune (validation-only), threshold-select, and log time-split models to MLflow."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

import joblib
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import mlflow
import mlflow.sklearn
import mlflow.xgboost
from mlflow import MlflowClient
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import ConfusionMatrixDisplay, average_precision_score
from xgboost import XGBClassifier

from ml.src.data.time_split import load_and_split_chronologically
from ml.src.evaluation.metrics import (
    compute_binary_metrics,
    select_threshold_on_validation,
)
from ml.src.features.pre_transaction import (
    PRE_TX_INPUT_FEATURES,
    REMOVED_LEAKY_FEATURES,
)
from ml.src.preprocessing.pipeline import build_pre_tx_preprocessor

PROJECT_ROOT = Path(__file__).resolve().parents[3]
RAW_CSV_PATH = (
    PROJECT_ROOT
    / "ml"
    / "data"
    / "raw"
    / "PS_20174392719_1491204439457_log.csv"
)
MODELS_DIR = PROJECT_ROOT / "ml" / "artifacts" / "models"
PREPROCESSORS_DIR = PROJECT_ROOT / "ml" / "artifacts" / "preprocessors"
REPORTS_DIR = PROJECT_ROOT / "ml" / "artifacts" / "reports"

EXPERIMENT_NAME = "BankGuard-Fraud-Detection"
REGISTRY_MODEL_NAME = "BankGuard-Fraud-TimeSplit"
MLFLOW_PORT = 5000
MLFLOW_URI = f"http://127.0.0.1:{MLFLOW_PORT}"


def _is_mlflow_up() -> bool:
    try:
        with urlopen(f"{MLFLOW_URI}/health", timeout=2) as resp:
            return resp.status == 200
    except (URLError, TimeoutError, OSError):
        return False


def _start_local_mlflow() -> subprocess.Popen | None:
    """Start local MLflow server against mlflow.db and mlartifacts/ if not running."""
    if _is_mlflow_up():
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
            str(MLFLOW_PORT),
        ],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("MLflow server exited prematurely during startup.")
        if _is_mlflow_up():
            return proc
        time.sleep(1)
    proc.terminate()
    raise TimeoutError("Timed out waiting for local MLflow server.")


def _save_confusion_matrix_plot(
    metrics: dict[str, Any],
    title: str,
    out_path: Path,
) -> None:
    cm = np.array(
        [
            [metrics["tn"], metrics["fp"]],
            [metrics["fn"], metrics["tp"]],
        ]
    )
    fig, ax = plt.subplots(figsize=(5.5, 5.0))
    ConfusionMatrixDisplay(
        confusion_matrix=cm,
        display_labels=["Legitimate", "Fraud"],
    ).plot(ax=ax, values_format="d")
    ax.set_title(title)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def _tune_logistic_regression(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    use_tuned_winners: bool = False,
) -> tuple[LogisticRegression, dict[str, Any], list[dict[str, Any]]]:
    configs = (
        [{"C": 1.0, "class_weight": "balanced"}]
        if use_tuned_winners
        else [
            {"C": 0.01, "class_weight": "balanced"},
            {"C": 0.1, "class_weight": "balanced"},
            {"C": 1.0, "class_weight": "balanced"},
            {"C": 10.0, "class_weight": "balanced"},
            {"C": 0.1, "class_weight": None},
            {"C": 1.0, "class_weight": None},
        ]
    )
    best_model = None
    best_cfg: dict[str, Any] = {}
    best_pr_auc = -1.0
    trials: list[dict[str, Any]] = []

    for cfg in configs:
        t0 = time.time()
        clf = LogisticRegression(
            C=cfg["C"],
            class_weight=cfg["class_weight"],
            solver="lbfgs",
            max_iter=500,
            random_state=42,
        )
        clf.fit(X_train, y_train)
        val_prob = clf.predict_proba(X_val)[:, 1]
        val_pr_auc = float(average_precision_score(y_val, val_prob))
        elapsed = round(time.time() - t0, 2)
        trials.append({**cfg, "val_pr_auc": val_pr_auc, "fit_seconds": elapsed})
        print(f"  [LogReg] cfg={cfg} -> val_pr_auc={val_pr_auc:.6f} ({elapsed}s)")
        if val_pr_auc > best_pr_auc:
            best_pr_auc = val_pr_auc
            best_model = clf
            best_cfg = dict(cfg)

    return best_model, best_cfg, trials


def _tune_random_forest(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    use_tuned_winners: bool = False,
) -> tuple[RandomForestClassifier, dict[str, Any], list[dict[str, Any]]]:
    configs = (
        [{"n_estimators": 100, "max_depth": 16, "min_samples_leaf": 5, "max_samples": 0.25, "class_weight": "balanced"}]
        if use_tuned_winners
        else [
            {"n_estimators": 100, "max_depth": 8, "min_samples_leaf": 5, "max_samples": 0.25, "class_weight": "balanced"},
            {"n_estimators": 100, "max_depth": 12, "min_samples_leaf": 5, "max_samples": 0.25, "class_weight": "balanced"},
            {"n_estimators": 100, "max_depth": 16, "min_samples_leaf": 5, "max_samples": 0.25, "class_weight": "balanced"},
            {"n_estimators": 100, "max_depth": 8, "min_samples_leaf": 5, "max_samples": 0.25, "class_weight": None},
            {"n_estimators": 100, "max_depth": 12, "min_samples_leaf": 5, "max_samples": 0.25, "class_weight": None},
            {"n_estimators": 100, "max_depth": 16, "min_samples_leaf": 5, "max_samples": 0.25, "class_weight": None},
        ]
    )
    best_model = None
    best_cfg: dict[str, Any] = {}
    best_pr_auc = -1.0
    trials: list[dict[str, Any]] = []

    for cfg in configs:
        t0 = time.time()
        clf = RandomForestClassifier(
            n_estimators=cfg["n_estimators"],
            max_depth=cfg["max_depth"],
            min_samples_leaf=cfg["min_samples_leaf"],
            max_samples=cfg["max_samples"],
            class_weight=cfg["class_weight"],
            n_jobs=-1,
            random_state=42,
        )
        clf.fit(X_train, y_train)
        val_prob = clf.predict_proba(X_val)[:, 1]
        val_pr_auc = float(average_precision_score(y_val, val_prob))
        elapsed = round(time.time() - t0, 2)
        trials.append({**cfg, "val_pr_auc": val_pr_auc, "fit_seconds": elapsed})
        print(f"  [RF] cfg={cfg} -> val_pr_auc={val_pr_auc:.6f} ({elapsed}s)")
        if val_pr_auc > best_pr_auc:
            best_pr_auc = val_pr_auc
            best_model = clf
            best_cfg = dict(cfg)

    return best_model, best_cfg, trials


def _tune_xgboost(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    use_tuned_winners: bool = False,
) -> tuple[XGBClassifier, dict[str, Any], list[dict[str, Any]]]:
    neg_count = int((y_train == 0).sum())
    pos_count = int((y_train == 1).sum())
    full_spw = float(neg_count / pos_count)
    sqrt_spw = float(np.sqrt(full_spw))

    configs = (
        [{"max_depth": 6, "learning_rate": 0.10, "n_estimators": 400, "scale_pos_weight": 1.0, "min_child_weight": 5}]
        if use_tuned_winners
        else [
            {"max_depth": 4, "learning_rate": 0.05, "n_estimators": 400, "scale_pos_weight": 1.0, "min_child_weight": 5},
            {"max_depth": 4, "learning_rate": 0.05, "n_estimators": 400, "scale_pos_weight": sqrt_spw, "min_child_weight": 5},
            {"max_depth": 4, "learning_rate": 0.05, "n_estimators": 400, "scale_pos_weight": full_spw, "min_child_weight": 5},
            {"max_depth": 6, "learning_rate": 0.05, "n_estimators": 400, "scale_pos_weight": 1.0, "min_child_weight": 5},
            {"max_depth": 6, "learning_rate": 0.05, "n_estimators": 400, "scale_pos_weight": sqrt_spw, "min_child_weight": 5},
            {"max_depth": 6, "learning_rate": 0.05, "n_estimators": 400, "scale_pos_weight": full_spw, "min_child_weight": 5},
            {"max_depth": 6, "learning_rate": 0.10, "n_estimators": 400, "scale_pos_weight": 1.0, "min_child_weight": 5},
            {"max_depth": 8, "learning_rate": 0.05, "n_estimators": 400, "scale_pos_weight": sqrt_spw, "min_child_weight": 5},
        ]
    )
    best_model = None
    best_cfg: dict[str, Any] = {}
    best_pr_auc = -1.0
    trials: list[dict[str, Any]] = []

    for cfg in configs:
        t0 = time.time()
        clf = XGBClassifier(
            n_estimators=cfg["n_estimators"],
            max_depth=cfg["max_depth"],
            learning_rate=cfg["learning_rate"],
            scale_pos_weight=cfg["scale_pos_weight"],
            min_child_weight=cfg["min_child_weight"],
            subsample=0.8,
            colsample_bytree=0.8,
            objective="binary:logistic",
            eval_metric="aucpr",
            early_stopping_rounds=30,
            tree_method="hist",
            n_jobs=-1,
            random_state=42,
        )
        clf.fit(
            X_train,
            y_train,
            eval_set=[(X_val, y_val)],
            verbose=False,
        )
        val_prob = clf.predict_proba(X_val)[:, 1]
        val_pr_auc = float(average_precision_score(y_val, val_prob))
        best_iter = int(getattr(clf, "best_iteration", cfg["n_estimators"] - 1))
        elapsed = round(time.time() - t0, 2)
        trial_rec = {
            **cfg,
            "best_iteration": best_iter,
            "effective_n_estimators": best_iter + 1,
            "val_pr_auc": val_pr_auc,
            "fit_seconds": elapsed,
        }
        trials.append(trial_rec)
        print(
            f"  [XGB] cfg={cfg} (best_trees={best_iter + 1}) -> "
            f"val_pr_auc={val_pr_auc:.6f} ({elapsed}s)"
        )
        if val_pr_auc > best_pr_auc:
            best_pr_auc = val_pr_auc
            best_model = clf
            best_cfg = dict(trial_rec)

    return best_model, best_cfg, trials


def _log_model_run_to_mlflow(
    *,
    run_name: str,
    model_family: str,
    model: Any,
    best_cfg: dict[str, Any],
    tuning_trials: list[dict[str, Any]],
    threshold_sweep: list[dict[str, float]],
    val_metrics: dict[str, Any],
    test_metrics: dict[str, Any],
    split_boundaries: dict[str, Any],
    input_features: list[str],
    encoded_features: list[str],
    removed_features: list[str],
    preprocessor_path: Path,
    local_model_path: Path,
) -> tuple[str, str]:
    """Log full parameters, split metadata, validation/test metrics, and artifacts to MLflow."""
    with mlflow.start_run(run_name=run_name) as run:
        run_id = run.info.run_id
        mlflow.log_params(
            {
                "model_type": model_family,
                "split_strategy": "chronological_70_15_15_no_shuffle",
                "dataset": "PaySim",
                "target": "isFraud",
                "input_feature_count": len(input_features),
                "encoded_feature_count": len(encoded_features),
                "removed_leaky_feature_count": len(removed_features),
                "input_features": json.dumps(input_features),
                "encoded_features": json.dumps(encoded_features),
                "removed_leaky_features": json.dumps(removed_features),
                "train_rows": split_boundaries["train"].row_count,
                "val_rows": split_boundaries["val"].row_count,
                "test_rows": split_boundaries["test"].row_count,
                "train_positives": split_boundaries["train"].positive_count,
                "val_positives": split_boundaries["val"].positive_count,
                "test_positives": split_boundaries["test"].positive_count,
                "train_split_dates": f"{split_boundaries['train'].sim_start} -> {split_boundaries['train'].sim_end}",
                "val_split_dates": f"{split_boundaries['val'].sim_start} -> {split_boundaries['val'].sim_end}",
                "test_split_dates": f"{split_boundaries['test'].sim_start} -> {split_boundaries['test'].sim_end}",
                "decision_threshold": val_metrics["threshold"],
                "threshold_selection_split": "validation_only_max_f1",
                "tuning_metric": "validation_pr_auc",
            }
        )
        for k, v in best_cfg.items():
            if k not in ("val_pr_auc", "fit_seconds"):
                mlflow.log_param(f"hp_{k}", str(v))

        # Validation metrics
        for metric_key in ("precision", "recall", "f1", "roc_auc", "pr_auc", "accuracy"):
            mlflow.log_metric(f"val_{metric_key}", val_metrics[metric_key])
        for cm_key in ("tn", "fp", "fn", "tp"):
            mlflow.log_metric(f"val_{cm_key}", val_metrics[cm_key])

        # Test metrics (evaluated once using validation-tuned model and validation-chosen threshold)
        for metric_key in ("precision", "recall", "f1", "roc_auc", "pr_auc", "accuracy"):
            mlflow.log_metric(f"test_{metric_key}", test_metrics[metric_key])
        for cm_key in ("tn", "fp", "fn", "tp"):
            mlflow.log_metric(f"test_{cm_key}", test_metrics[cm_key])

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            summary_payload = {
                "run_name": run_name,
                "model_family": model_family,
                "best_hyperparameters": best_cfg,
                "input_features": input_features,
                "encoded_features": encoded_features,
                "removed_leaky_features": removed_features,
                "split_boundaries": {k: asdict(v) for k, v in split_boundaries.items()},
                "val_metrics": val_metrics,
                "test_metrics": test_metrics,
                "tuning_trials": tuning_trials,
                "threshold_sweep": threshold_sweep,
            }
            summary_file = tmp / f"{run_name}_summary.json"
            summary_file.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")
            mlflow.log_artifact(str(summary_file), artifact_path="reports")

            val_cm_png = tmp / f"{run_name}_val_cm.png"
            test_cm_png = tmp / f"{run_name}_test_cm.png"
            _save_confusion_matrix_plot(val_metrics, f"{run_name} - Validation CM", val_cm_png)
            _save_confusion_matrix_plot(test_metrics, f"{run_name} - Test CM", test_cm_png)
            mlflow.log_artifact(str(val_cm_png), artifact_path="reports")
            mlflow.log_artifact(str(test_cm_png), artifact_path="reports")
            mlflow.log_artifact(str(preprocessor_path), artifact_path="preprocessor")

        if isinstance(model, XGBClassifier):
            model_info = mlflow.xgboost.log_model(
                model,
                name="model",
                model_format="json",
            )
        else:
            model_info = mlflow.sklearn.log_model(
                model,
                name="model",
                skops_trusted_types=["sklearn.tree._tree.Tree"],
            )

        joblib.dump(model, local_model_path)
        return run_id, model_info.model_uri


def main(use_tuned_winners: bool = False) -> None:
    """Execute Phase 2 leakage-free chronological training, tuning, evaluation, and MLflow logging."""
    os.environ["MLFLOW_DISABLE_AGENT_HINT"] = "1"
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    PREPROCESSORS_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    print("=== STEP 1 & 2: LOAD RAW DATA, DROP LEAKY FEATURES, CHRONOLOGICAL 70/15/15 SPLIT ===")
    split_data = load_and_split_chronologically(RAW_CSV_PATH, train_frac=0.70, val_frac=0.15)
    print(f"Input features retained ({len(PRE_TX_INPUT_FEATURES)}): {PRE_TX_INPUT_FEATURES}")
    print(f"Leaky features removed ({len(REMOVED_LEAKY_FEATURES)}): {REMOVED_LEAKY_FEATURES}")
    for key in ("train", "val", "test"):
        b = split_data.boundaries[key]
        print(
            f"  {b.name.upper():5s}: rows={b.row_count:,} [{b.row_start}:{b.row_end_exclusive}), "
            f"pos={b.positive_count:,} ({b.positive_rate*100:.6f}%), "
            f"bounds={b.sim_start} -> {b.sim_end}"
        )

    print("\n=== STEP 3: FIT PREPROCESSOR ON TRAINING SET ONLY ===")
    preprocessor = build_pre_tx_preprocessor()
    X_train_proc = preprocessor.fit_transform(split_data.X_train).astype(np.float32)
    X_val_proc = preprocessor.transform(split_data.X_val).astype(np.float32)
    X_test_proc = preprocessor.transform(split_data.X_test).astype(np.float32)

    encoded_features = list(preprocessor.get_feature_names_out())
    print(f"Encoded feature count: {len(encoded_features)} -> {encoded_features}")
    print(f"Shapes: X_train={X_train_proc.shape}, X_val={X_val_proc.shape}, X_test={X_test_proc.shape}")

    preprocessor_path = PREPROCESSORS_DIR / "time_split_preprocessor.pkl"
    joblib.dump(preprocessor, preprocessor_path)
    print(f"Saved preprocessor: {preprocessor_path}")

    y_train = split_data.y_train.to_numpy()
    y_val = split_data.y_val.to_numpy()
    y_test = split_data.y_test.to_numpy()

    print("\n=== STEP 4 & 5: TRAIN & TUNE ON VALIDATION ONLY, CHOOSE THRESHOLD ON VALIDATION ONLY ===")
    print("Tuning Logistic Regression...")
    lr_model, lr_cfg, lr_trials = _tune_logistic_regression(
        X_train_proc, y_train, X_val_proc, y_val, use_tuned_winners=use_tuned_winners
    )

    print("\nTuning Random Forest...")
    rf_model, rf_cfg, rf_trials = _tune_random_forest(
        X_train_proc, y_train, X_val_proc, y_val, use_tuned_winners=use_tuned_winners
    )

    print("\nTuning XGBoost...")
    xgb_model, xgb_cfg, xgb_trials = _tune_xgboost(
        X_train_proc, y_train, X_val_proc, y_val, use_tuned_winners=use_tuned_winners
    )

    model_specs = [
        ("LogisticRegression", "LogReg-TimeSplit-PreTx", lr_model, lr_cfg, lr_trials, MODELS_DIR / "time_split_logreg.pkl"),
        ("RandomForest", "RandomForest-TimeSplit-PreTx", rf_model, rf_cfg, rf_trials, MODELS_DIR / "time_split_random_forest.pkl"),
        ("XGBoost", "XGBoost-TimeSplit-PreTx", xgb_model, xgb_cfg, xgb_trials, MODELS_DIR / "time_split_xgboost.pkl"),
    ]

    mlflow_proc = _start_local_mlflow()
    results_summary: list[dict[str, Any]] = []
    try:
        mlflow.set_tracking_uri(MLFLOW_URI)
        mlflow.set_experiment(EXPERIMENT_NAME)
        client = MlflowClient()

        print("\n=== STEP 6: EVALUATE VALIDATION & TEST AND LOG TO MLFLOW ===")
        for family, run_name, clf, best_cfg, trials, local_path in model_specs:
            val_prob = clf.predict_proba(X_val_proc)[:, 1]
            best_thresh, sweep = select_threshold_on_validation(y_val, val_prob)
            val_metrics = compute_binary_metrics(y_val, val_prob, best_thresh)

            test_prob = clf.predict_proba(X_test_proc)[:, 1]
            test_metrics = compute_binary_metrics(y_test, test_prob, best_thresh)

            run_id, model_uri = _log_model_run_to_mlflow(
                run_name=run_name,
                model_family=family,
                model=clf,
                best_cfg=best_cfg,
                tuning_trials=trials,
                threshold_sweep=sweep,
                val_metrics=val_metrics,
                test_metrics=test_metrics,
                split_boundaries=split_data.boundaries,
                input_features=PRE_TX_INPUT_FEATURES,
                encoded_features=encoded_features,
                removed_features=REMOVED_LEAKY_FEATURES,
                preprocessor_path=preprocessor_path,
                local_model_path=local_path,
            )

            print(f"\n--- {family} (Run: {run_name}, run_id={run_id}) ---")
            print(f"Best HP (tuned on Val PR-AUC): {best_cfg}")
            print(f"Decision threshold (chosen on Val F1): {best_thresh}")
            print(f"Validation metrics: {val_metrics}")
            print(f"Test metrics      : {test_metrics}")

            results_summary.append(
                {
                    "family": family,
                    "run_name": run_name,
                    "run_id": run_id,
                    "model_uri": model_uri,
                    "best_cfg": best_cfg,
                    "val_metrics": val_metrics,
                    "test_metrics": test_metrics,
                }
            )

        # Select best model strictly by Validation PR-AUC (tie-breaker Validation F1)
        best_entry = max(
            results_summary,
            key=lambda item: (item["val_metrics"]["pr_auc"], item["val_metrics"]["f1"]),
        )
        print("\n=== STEP 7: REGISTER BEST MODEL IN MLFLOW MODEL REGISTRY ===")
        print(
            f"Best model selected by Validation PR-AUC: {best_entry['family']} "
            f"(val_pr_auc={best_entry['val_metrics']['pr_auc']:.6f}, run_id={best_entry['run_id']})"
        )
        reg = mlflow.register_model(model_uri=best_entry["model_uri"], name=REGISTRY_MODEL_NAME)
        client.set_registered_model_alias(
            name=REGISTRY_MODEL_NAME,
            alias="champion",
            version=str(reg.version),
        )
        print(
            f"Registered model '{reg.name}' version={reg.version} with alias='champion' "
            f"(from run_id={best_entry['run_id']}, model_uri={best_entry['model_uri']})"
        )
        loaded_champ = mlflow.pyfunc.load_model(f"models:/{REGISTRY_MODEL_NAME}@champion")
        print(f"Verified loading registered champion model from MLflow: {type(loaded_champ).__name__}")

        # Save confusion matrix PNG for best test model and full report JSON
        best_cm_path = REPORTS_DIR / "time_split_best_test_confusion_matrix.png"
        _save_confusion_matrix_plot(
            best_entry["test_metrics"],
            f"{best_entry['run_name']} - Test Confusion Matrix",
            best_cm_path,
        )
        report_json_path = REPORTS_DIR / "time_split_results.json"
        report_json_path.write_text(
            json.dumps(
                {
                    "split_boundaries": {
                        k: asdict(v) for k, v in split_data.boundaries.items()
                    },
                    "input_features": PRE_TX_INPUT_FEATURES,
                    "encoded_features": encoded_features,
                    "removed_leaky_features": REMOVED_LEAKY_FEATURES,
                    "models": results_summary,
                    "best_model": {
                        "family": best_entry["family"],
                        "run_name": best_entry["run_name"],
                        "run_id": best_entry["run_id"],
                        "registry_name": reg.name,
                        "registry_version": str(reg.version),
                        "registry_alias": "champion",
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Saved report JSON: {report_json_path}")
    finally:
        if mlflow_proc is not None:
            mlflow_proc.terminate()
            mlflow_proc.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train and evaluate leakage-free time-split models.")
    parser.add_argument(
        "--use-tuned-winners",
        action="store_true",
        help="Train only the validation-selected winning hyperparameters instead of running full grid search.",
    )
    args = parser.parse_args()
    main(use_tuned_winners=args.use_tuned_winners)
