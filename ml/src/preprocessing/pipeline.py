"""Preprocessing pipeline fitted strictly on the training split."""

import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from ml.src.features.pre_transaction import (
    PRE_TX_CATEGORICAL_FEATURES,
    PRE_TX_NUMERIC_FEATURES,
)


def build_pre_tx_preprocessor() -> ColumnTransformer:
    """Create the ColumnTransformer for the 9 pre-transaction features."""
    numeric_pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
        ]
    )
    categorical_pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="most_frequent")),
            (
                "encoder",
                OneHotEncoder(
                    handle_unknown="ignore",
                    sparse_output=False,
                    dtype=np.float32,
                ),
            ),
        ]
    )
    return ColumnTransformer(
        transformers=[
            ("numeric", numeric_pipeline, PRE_TX_NUMERIC_FEATURES),
            ("categorical", categorical_pipeline, PRE_TX_CATEGORICAL_FEATURES),
        ]
    )
