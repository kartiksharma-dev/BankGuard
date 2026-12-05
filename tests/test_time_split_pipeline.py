"""Unit tests for the leakage-free pre-transaction feature and time-split pipeline."""

import numpy as np
import pandas as pd
import pytest

from ml.src.data.time_split import load_and_split_chronologically
from ml.src.evaluation.metrics import (
    compute_binary_metrics,
    select_threshold_on_validation,
)
from ml.src.features.pre_transaction import (
    PRE_TX_INPUT_FEATURES,
    REMOVED_LEAKY_FEATURES,
    build_pre_transaction_features,
)
from ml.src.preprocessing.pipeline import build_pre_tx_preprocessor


def test_pre_transaction_features_exclude_all_leaky_columns():
    raw = pd.DataFrame(
        {
            "step": [1, 2],
            "type": ["PAYMENT", "TRANSFER"],
            "amount": [100.0, 500.0],
            "nameOrig": ["C1", "C2"],
            "oldbalanceOrg": [1000.0, 500.0],
            "newbalanceOrig": [900.0, 0.0],
            "nameDest": ["M1", "C3"],
            "oldbalanceDest": [0.0, 200.0],
            "newbalanceDest": [0.0, 700.0],
            "isFraud": [0, 1],
            "isFlaggedFraud": [0, 1],
        }
    )

    feats = build_pre_transaction_features(raw)

    assert list(feats.columns) == PRE_TX_INPUT_FEATURES
    for leaky in REMOVED_LEAKY_FEATURES + ["nameOrig", "nameDest", "isFraud"]:
        assert leaky not in feats.columns

    assert np.isclose(feats.loc[0, "amount_to_old_balance_ratio"], 100.0 / 1001.0)
    assert np.isclose(feats.loc[1, "amount_to_old_dest_balance_ratio"], 500.0 / 201.0)
    assert feats.loc[1, "transaction_hour"] == 2
    assert feats.loc[1, "transaction_day"] == 0


def test_load_and_split_chronologically_orders_without_shuffling(tmp_path):
    csv_path = tmp_path / "synthetic_paysim.csv"
    # Deliberately supply unsorted steps to verify stable chronological sorting.
    rows = []
    for idx, step in enumerate([10, 1, 5, 2, 8, 4, 7, 3, 9, 6, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]):
        rows.append(
            {
                "step": step,
                "type": "TRANSFER" if idx % 2 == 0 else "PAYMENT",
                "amount": float(100 + idx),
                "nameOrig": f"C{idx}",
                "oldbalanceOrg": 1000.0,
                "newbalanceOrig": 900.0,
                "nameDest": f"D{idx}",
                "oldbalanceDest": 500.0,
                "newbalanceDest": 600.0,
                "isFraud": 1 if step in (2, 15, 20) else 0,
                "isFlaggedFraud": 0,
            }
        )
    pd.DataFrame(rows).to_csv(csv_path, index=False)

    split_data = load_and_split_chronologically(csv_path, train_frac=0.70, val_frac=0.15)

    assert len(split_data.X_train) == 14
    assert len(split_data.X_val) == 3
    assert len(split_data.X_test) == 3
    assert split_data.X_train["step"].max() <= split_data.X_val["step"].min()
    assert split_data.X_val["step"].max() <= split_data.X_test["step"].min()
    assert split_data.boundaries["train"].step_max == 14
    assert split_data.boundaries["val"].step_min == 15
    assert split_data.boundaries["test"].step_min == 18


def test_preprocessor_fits_cleanly_and_outputs_13_features():
    df = pd.DataFrame(
        {
            "step": [1, 2, 3, 4, 5],
            "type": ["CASH_IN", "CASH_OUT", "DEBIT", "PAYMENT", "TRANSFER"],
            "amount": [10.0, 20.0, 30.0, 40.0, 50.0],
            "oldbalanceOrg": [100.0, 200.0, 300.0, 400.0, 500.0],
            "oldbalanceDest": [0.0, 50.0, 100.0, 150.0, 200.0],
        }
    )
    feats = build_pre_transaction_features(df)
    prep = build_pre_tx_preprocessor()
    out = prep.fit_transform(feats)

    assert out.shape == (5, 13)
    assert len(prep.get_feature_names_out()) == 13


def test_threshold_selection_and_metrics():
    y_val = np.array([0, 0, 0, 1, 1], dtype=np.int8)
    y_prob = np.array([0.05, 0.15, 0.25, 0.70, 0.85])

    best_t, sweep = select_threshold_on_validation(y_val, y_prob)
    assert 0.26 <= best_t <= 0.70
    assert len(sweep) > 50

    metrics = compute_binary_metrics(y_val, y_prob, best_t)
    assert metrics["precision"] == pytest.approx(1.0)
    assert metrics["recall"] == pytest.approx(1.0)
    assert metrics["f1"] == pytest.approx(1.0)
    assert metrics["accuracy"] == pytest.approx(1.0)
    assert (metrics["tn"], metrics["fp"], metrics["fn"], metrics["tp"]) == (3, 0, 0, 2)
