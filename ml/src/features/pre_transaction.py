"""Leakage-free pre-transaction feature selection and engineering for PaySim data."""

from typing import Final
import pandas as pd

RAW_PRE_TX_FEATURES: Final[list[str]] = [
    "step",
    "type",
    "amount",
    "oldbalanceOrg",
    "oldbalanceDest",
]

ENGINEERED_PRE_TX_FEATURES: Final[list[str]] = [
    "amount_to_old_balance_ratio",
    "amount_to_old_dest_balance_ratio",
    "transaction_hour",
    "transaction_day",
]

PRE_TX_INPUT_FEATURES: Final[list[str]] = [
    *RAW_PRE_TX_FEATURES,
    *ENGINEERED_PRE_TX_FEATURES,
]

PRE_TX_NUMERIC_FEATURES: Final[list[str]] = [
    "step",
    "amount",
    "oldbalanceOrg",
    "oldbalanceDest",
    "amount_to_old_balance_ratio",
    "amount_to_old_dest_balance_ratio",
    "transaction_hour",
    "transaction_day",
]

PRE_TX_CATEGORICAL_FEATURES: Final[list[str]] = ["type"]

REMOVED_LEAKY_FEATURES: Final[list[str]] = [
    "newbalanceOrig",
    "newbalanceDest",
    "isFlaggedFraud",
    "balance_change_orig",
    "balance_change_dest",
    "balance_error_orig",
    "balance_error_dest",
    "amount_to_new_balance_ratio",
]

TARGET_COLUMN: Final[str] = "isFraud"


def build_pre_transaction_features(df: pd.DataFrame) -> pd.DataFrame:
    """Build the 9-feature input dataframe containing only pre-transaction attributes.

    Excludes identifiers (nameOrig, nameDest) and all post-transaction or
    label-derived columns (newbalanceOrig, newbalanceDest, isFlaggedFraud, and
    any balance-change/balance-error/new-balance ratios).
    """
    missing = [col for col in RAW_PRE_TX_FEATURES if col not in df.columns]
    if missing:
        raise ValueError(f"Dataset is missing required columns: {missing}")

    features = df[RAW_PRE_TX_FEATURES].copy()
    features["amount_to_old_balance_ratio"] = features["amount"] / (
        features["oldbalanceOrg"] + 1.0
    )
    features["amount_to_old_dest_balance_ratio"] = features["amount"] / (
        features["oldbalanceDest"] + 1.0
    )
    features["transaction_hour"] = features["step"] % 24
    features["transaction_day"] = features["step"] // 24

    return features[PRE_TX_INPUT_FEATURES]
