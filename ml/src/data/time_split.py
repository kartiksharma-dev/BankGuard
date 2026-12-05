"""Chronological train/validation/test splitting utilities."""

from dataclasses import dataclass
from pathlib import Path
import pandas as pd

from ml.src.features.pre_transaction import (
    RAW_PRE_TX_FEATURES,
    TARGET_COLUMN,
    build_pre_transaction_features,
)


@dataclass(frozen=True)
class SplitBoundary:
    """Metadata describing one chronological split partition."""

    name: str
    row_start: int
    row_end_exclusive: int
    row_count: int
    positive_count: int
    positive_rate: float
    step_min: int
    step_max: int
    sim_start: str
    sim_end: str


@dataclass
class TimeSplitData:
    """Container holding leakage-free chronological train, validation, and test splits."""

    X_train: pd.DataFrame
    y_train: pd.Series
    X_val: pd.DataFrame
    y_val: pd.Series
    X_test: pd.DataFrame
    y_test: pd.Series
    boundaries: dict[str, SplitBoundary]


def format_step_as_sim_time(step: int) -> str:
    """Format PaySim integer hour step (1-based) as simulation day/hour string."""
    day = int(step) // 24
    hour = int(step) % 24
    return f"step {int(step)} (Sim Day {day}, Hour {hour:02d})"


def _build_boundary(
    name: str,
    df_slice: pd.DataFrame,
    row_start: int,
    row_end_exclusive: int,
) -> SplitBoundary:
    pos_count = int(df_slice[TARGET_COLUMN].sum())
    row_count = len(df_slice)
    step_min = int(df_slice["step"].min())
    step_max = int(df_slice["step"].max())
    return SplitBoundary(
        name=name,
        row_start=row_start,
        row_end_exclusive=row_end_exclusive,
        row_count=row_count,
        positive_count=pos_count,
        positive_rate=pos_count / row_count if row_count > 0 else 0.0,
        step_min=step_min,
        step_max=step_max,
        sim_start=format_step_as_sim_time(step_min),
        sim_end=format_step_as_sim_time(step_max),
    )


def load_and_split_chronologically(
    csv_path: Path,
    train_frac: float = 0.70,
    val_frac: float = 0.15,
) -> TimeSplitData:
    """Load PaySim CSV, order by step without shuffling, and split 70/15/15 by time."""
    if not (0.0 < train_frac < 1.0 and 0.0 < val_frac < 1.0 and train_frac + val_frac < 1.0):
        raise ValueError("train_frac and val_frac must sum to less than 1.0.")

    usecols = [*RAW_PRE_TX_FEATURES, TARGET_COLUMN]
    df = pd.read_csv(csv_path, usecols=usecols)

    # Preserve exact original order within equal step values if already sorted,
    # otherwise sort stably by simulation time step without shuffling.
    if not df["step"].is_monotonic_increasing:
        df = df.sort_values("step", kind="mergesort").reset_index(drop=True)

    n_rows = len(df)
    train_end = int(n_rows * train_frac)
    val_end = int(n_rows * (train_frac + val_frac))

    df_train = df.iloc[:train_end]
    df_val = df.iloc[train_end:val_end]
    df_test = df.iloc[val_end:]

    boundaries = {
        "train": _build_boundary("train", df_train, 0, train_end),
        "val": _build_boundary("val", df_val, train_end, val_end),
        "test": _build_boundary("test", df_test, val_end, n_rows),
    }

    return TimeSplitData(
        X_train=build_pre_transaction_features(df_train),
        y_train=df_train[TARGET_COLUMN].astype("int8").reset_index(drop=True),
        X_val=build_pre_transaction_features(df_val),
        y_val=df_val[TARGET_COLUMN].astype("int8").reset_index(drop=True),
        X_test=build_pre_transaction_features(df_test),
        y_test=df_test[TARGET_COLUMN].astype("int8").reset_index(drop=True),
        boundaries=boundaries,
    )
