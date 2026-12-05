"""Classification evaluation and validation-only threshold selection helpers."""

from typing import Any
import numpy as np
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)


def compute_binary_metrics(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    threshold: float,
) -> dict[str, Any]:
    """Compute exact unrounded classification metrics and confusion matrix counts."""
    y_pred = (y_prob >= threshold).astype(np.int8)
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred, labels=[0, 1]).ravel()
    return {
        "threshold": float(threshold),
        "precision": float(precision_score(y_true, y_pred, zero_division=0)),
        "recall": float(recall_score(y_true, y_pred, zero_division=0)),
        "f1": float(f1_score(y_true, y_pred, zero_division=0)),
        "roc_auc": float(roc_auc_score(y_true, y_prob)),
        "pr_auc": float(average_precision_score(y_true, y_prob)),
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "tn": int(tn),
        "fp": int(fp),
        "fn": int(fn),
        "tp": int(tp),
    }


def select_threshold_on_validation(
    y_val: np.ndarray,
    y_val_prob: np.ndarray,
) -> tuple[float, list[dict[str, float]]]:
    """Select the decision threshold maximizing F1 strictly on validation predictions."""
    candidate_thresholds = np.concatenate(
        [
            np.array([0.001, 0.005]),
            np.round(np.arange(0.01, 1.00, 0.01), 2),
            np.array([0.995, 0.999]),
        ]
    )

    sweep_records: list[dict[str, float]] = []
    best_threshold = 0.50
    best_f1 = -1.0
    best_precision = -1.0

    for thresh in candidate_thresholds:
        t = float(thresh)
        y_pred = (y_val_prob >= t).astype(np.int8)
        p = float(precision_score(y_val, y_pred, zero_division=0))
        r = float(recall_score(y_val, y_pred, zero_division=0))
        f1 = float(f1_score(y_val, y_pred, zero_division=0))
        sweep_records.append(
            {
                "threshold": t,
                "val_precision": p,
                "val_recall": r,
                "val_f1": f1,
            }
        )
        if f1 > best_f1 or (f1 == best_f1 and p > best_precision):
            best_f1 = f1
            best_precision = p
            best_threshold = t

    return best_threshold, sweep_records
