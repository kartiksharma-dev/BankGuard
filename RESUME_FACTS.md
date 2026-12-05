# BankGuard — Verified Resume Facts & Audit Report

Generated from direct inspection and execution inside `BankGuard` on 2026-11-30. Every metric below comes from commands actually run in `.venv` (`Python 3.10.0`), with raw outputs preserved in the command-evidence section at the end. Nothing is estimated, fabricated, or rounded up.

---

## 1. Dataset & Split Summary

| Property | Value |
| --- | --- |
| Dataset path | `ml/data/raw/PS_20174392719_1491204439457_log.csv` (PaySim) |
| Total rows | `6,362,620` |
| Total raw columns | `11` (`step`, `type`, `amount`, `nameOrig`, `oldbalanceOrg`, `newbalanceOrig`, `nameDest`, `oldbalanceDest`, `newbalanceDest`, `isFraud`, `isFlaggedFraud`) |
| Positive class (`isFraud = 1`) | `8,213` (`0.00129082` / `0.129082%`) |
| Negative class (`isFraud = 0`) | `6,354,407` (`99.870918%`) |
| Timestamp / time column | No calendar `timestamp` column (`Has 'timestamp' column: False`). Time is PaySim integer simulation hour `step` from `1` to `743` (`743` hours, monotonic increasing, equivalent to `Sim Day 0, Hour 01` through `Sim Day 30, Hour 23`). |
| Features before removing leaky ones | `17` input features (`21` encoded columns after One-Hot Encoding `type`) in the legacy engineered production model (`fraud_xgboost_engineered.pkl` / `BankGuard-Fraud-XGBoost@production`); baseline `fraud_xgboost.pkl` used `8` input features (`12` encoded columns). |
| Features after removing leaky ones | `9` pre-transaction input features (`13` encoded columns after One-Hot Encoding `type`). (`8` leaky post-transaction/flag features removed.) |
| Chronological split sizes (70% / 15% / 15%, no shuffle) | **Train:** `4,453,834` rows (`3,643` fraud, `0.081795%`), `step 1` (`Sim Day 0, Hour 01`) to `step 323` (`Sim Day 13, Hour 11`)<br>**Validation:** `954,393` rows (`562` fraud, `0.058886%`), `step 323` (`Sim Day 13, Hour 11`) to `step 378` (`Sim Day 15, Hour 18`)<br>**Test:** `954,393` rows (`4,008` fraud, `0.419953%`), `step 378` (`Sim Day 15, Hour 18`) to `step 743` (`Sim Day 30, Hour 23`) |

---

## 2. Phase 1 Leakage & Feature Audit Summary

### Feature Availability Classification (Legacy 17-Input Engineered Model)

- **AVAILABLE BEFORE transaction completes (9 input features → 13 encoded columns, RETAINED):**
  `step`, `type` (one-hot encoded into `CASH_IN`, `CASH_OUT`, `DEBIT`, `PAYMENT`, `TRANSFER`), `amount`, `oldbalanceOrg`, `oldbalanceDest`, `amount_to_old_balance_ratio` (`amount / (oldbalanceOrg + 1)`), `amount_to_old_dest_balance_ratio` (`amount / (oldbalanceDest + 1)`), `transaction_hour` (`step % 24`), `transaction_day` (`step // 24`).
- **KNOWN ONLY AFTER transaction completes / label-derived (8 input features, REMOVED):**
  `newbalanceOrig`, `newbalanceDest`, `isFlaggedFraud` (`16/16` flagged rows have `isFraud = 1`, `100%` fraud rate; hardcoded to `0` in `simulator/feature_mapping.py`), `balance_change_orig` (`oldbalanceOrg - newbalanceOrig`), `balance_change_dest` (`newbalanceDest - oldbalanceDest`), `balance_error_orig` (`oldbalanceOrg - amount - newbalanceOrig`), `balance_error_dest` (`oldbalanceDest + amount - newbalanceDest`), `amount_to_new_balance_ratio` (`amount / (newbalanceOrig + 1)`).

### Leakage Findings in the Original Pipeline

- **Random split temporal leakage:** `train_test_split(..., test_size=0.20, random_state=42, stratify=y)` caused both train (`5,090,096` rows) and test (`1,272,524` rows) to span the full time horizon (`step 1..743`).
- **Cross-split feature duplicates:** While exact 11-column raw rows had `0` duplicates (due to `nameOrig`/`nameDest`), after dropping IDs there were `543` duplicate rows in the dataset and **`178` test rows whose exact feature vector also appeared in `X_train`** (both in 8-feature and 17-feature spaces).
- **Near-perfect / post-transaction predictors:** `balance_change_orig` alone had single-feature ROC-AUC `0.965489` (#1 XGBoost gain importance `143551.9375`); `balance_error_orig` had single-feature ROC-AUC `0.889565` (`balance_error_orig == 0` held for `98.4537%` of fraud vs `14.8013%` of non-fraud); `newbalanceOrig == 0` held for `98.0519%` of fraud vs `56.6774%` of non-fraud; `isFlaggedFraud == 1` had `1.0` (`100%`) fraud rate across all `16` flagged rows.
- **Preprocessing fit:** `SimpleImputer`, `StandardScaler`, and `OneHotEncoder` were fitted on `X_train` only (no SMOTE/resampling was used), though `X_train` itself suffered from random-split temporal leakage.

---

## 3. Leakage-Free Time-Split Model Results (Validation & Test)

All models were trained on the chronological 70% training split (`4,453,834` rows, preprocessor fitted on train only), tuned strictly by **Validation PR-AUC**, and thresholded strictly by **Validation F1**, then evaluated **once** on the chronological 15% test split (`954,393` rows) with that unchanged threshold.

### Logistic Regression (`LogReg-TimeSplit-PreTx`)
- **Tuned hyperparameters (Val PR-AUC):** `C=1.0`, `class_weight="balanced"`, `solver="lbfgs"`, `max_iter=500`, `random_state=42`
- **Decision threshold (chosen on Validation F1):** `0.999`
- **MLflow run ID:** `34a5553f2a214da6961546ad5cd4e82f`

| Metric | Validation (`step 323..378`) | Test (`step 378..743`) |
| --- | --- | --- |
| Precision | `0.25040650406504067` | `0.779373368146214` |
| Recall | `0.27402135231316727` | `0.29790419161676646` |
| F1 | `0.2616822429906542` | `0.43104693140794226` |
| ROC-AUC | `0.9859360143668773` | `0.9801615026233145` |
| PR-AUC | `0.20199123024453614` | `0.4532369637173709` |
| Accuracy | `0.9990894736235492` | `0.996697377285877` |

### Random Forest (`RandomForest-TimeSplit-PreTx`) — Best Model
- **Tuned hyperparameters (Val PR-AUC):** `n_estimators=100`, `max_depth=16`, `min_samples_leaf=5`, `max_samples=0.25`, `class_weight="balanced"`, `random_state=42`
- **Decision threshold (chosen on Validation F1):** `0.74`
- **MLflow run ID:** `87d600664ca547f392d5858c1b9d2504`
- **MLflow Registry:** `BankGuard-Fraud-TimeSplit`, Version `1`, alias `champion`

| Metric | Validation (`step 323..378`) | Test (`step 378..743`) |
| --- | --- | --- |
| Precision | `0.9432485322896281` | `0.9907701182578598` |
| Recall | `0.8576512455516014` | `0.8570359281437125` |
| F1 | `0.8984156570363467` | `0.9190635451505017` |
| ROC-AUC | `0.9999782148415908` | `0.9999788373662248` |
| PR-AUC | `0.96612485274047` | `0.9947335895049633` |
| Accuracy | `0.9998857912830459` | `0.9993660892315849` |

### XGBoost (`XGBoost-TimeSplit-PreTx`)
- **Tuned hyperparameters (Val PR-AUC):** `max_depth=6`, `learning_rate=0.1`, `n_estimators=400` (`early_stopping_rounds=30`, `best_iteration=128`, `effective_n_estimators=129`), `scale_pos_weight=1.0`, `min_child_weight=5`, `subsample=0.8`, `colsample_bytree=0.8`, `tree_method="hist"`, `eval_metric="aucpr"`, `random_state=42`
- **Decision threshold (chosen on Validation F1):** `0.43`
- **MLflow run ID:** `255e682860344cae8ae0d2d6191a1554`

| Metric | Validation (`step 323..378`) | Test (`step 378..743`) |
| --- | --- | --- |
| Precision | `0.9191321499013807` | `0.9781294964028777` |
| Recall | `0.8291814946619217` | `0.8480538922155688` |
| F1 | `0.8718428437792329` | `0.9084591741280236` |
| ROC-AUC | `0.999900755153284` | `0.9998984561640567` |
| PR-AUC | `0.9161483927430563` | `0.9786410473638355` |
| Accuracy | `0.9998564532640117` | `0.9992822663200589` |

### Best Model Test Confusion Matrix (`RandomForest-TimeSplit-PreTx`, threshold `0.74`)

|  | Predicted Legitimate (`0`) | Predicted Fraud (`1`) |
| --- | --- | --- |
| **Actual Legitimate (`0`)** | `950,353` (TN) | `32` (FP) |
| **Actual Fraud (`1`)** | `573` (FN) | `3,435` (TP) |

---

## 4. Old Random-Split XGBoost vs New Time-Split Score

| Metric (Test Set) | Old Random-Split XGBoost (21 features, leaky, `@production`) | Old Random-Split Baseline XGBoost (12 features, leaky) | New Time-Split XGBoost (13 pre-tx features) | New Time-Split Best: Random Forest (13 pre-tx features, `@champion`) |
| --- | --- | --- | --- | --- |
| Precision | `0.9873493975903614` | `0.26218729955099424` | `0.9781294964028777` | `0.9907701182578598` |
| Recall | `0.9975654290931223` | `0.9951308581862447` | `0.8480538922155688` | `0.8570359281437125` |
| F1 | `0.992431123221314` | `0.41502728772686887` | `0.9084591741280236` | `0.9190635451505017` |
| ROC-AUC | `0.9997474375086445` | `0.9998337991157689` | `0.9998984561640567` | `0.9999788373662248` |
| PR-AUC | `0.9986538753959054` | `0.9623662514135243` | `0.9786410473638355` | `0.9947335895049633` |
| Accuracy | `0.9999803540051111` | `0.9963780643822828` | `0.9992822663200589` | `0.9993660892315849` |
| Confusion Matrix | `[[1270860, 21], [4, 1639]]` | `[[1266280, 4601], [8, 1635]]` | `[[950309, 76], [609, 3399]]` | `[[950353, 32], [573, 3435]]` |

**One-line explanation:** Removing 8 post-transaction/flag-leaky features (such as `balance_change_orig`, `newbalanceOrig`, `balance_error_orig`, and `isFlaggedFraud`) and replacing the shuffled 80/20 split (which leaked future `step` values and 178 duplicate feature vectors across train/test) with a chronological 70/15/15 split eliminates unrealistic post-completion signals, dropping XGBoost test recall from `0.997565` (4 missed frauds) to `0.848054` (609 missed frauds) and F1 from `0.992431` to `0.908459`. *(Note: Test precision and PR-AUC on the newest 15% remain high partly because PaySim fraud prevalence is 7.13x higher in steps `378..743` (`0.4200%`) than in validation steps `323..378` (`0.0589%`), and PaySim fraudsters target `amount ≈ oldbalanceOrg`, which remains a pre-transaction feature.)*

---

## 5. Automated Tests

Command run: `.\.venv\Scripts\python.exe -m pytest -q`

```text
194 passed, 10 warnings in 20.68s
```

*(Includes 190 pre-existing tests across `tests/` and `simulator/test_simulator.py` plus 4 new unit tests in `tests/test_time_split_pipeline.py`; backend DB and MLflow tests use mocked/in-memory SQLite fixtures.)*

---

## 6. API Latency

- **Live `POST /api/v1/risk/score` (FastAPI + MLflow XGBoost + PostgreSQL persistence):** **NOT MEASURED**
  - Reason: Local PostgreSQL server at `localhost:5432` is not running (`pg_isready.exe -h localhost -p 5432` returned `localhost:5432 - no response`), so probing `POST /api/v1/risk/score` against `uvicorn` returned `HTTP 500 {"detail":"Transaction scoring failed."}`.
- **Supplementary in-memory HTTP ML scoring (`POST /api/v1/simulator/transactions`, live `uvicorn` + real MLflow `BankGuard-Fraud-XGBoost@production` model, no PostgreSQL I/O, `n=250` requests):**
  - `p50`: `13.3403 ms`
  - `p95`: `14.4910 ms`
  - (`min = 11.8779 ms`, `mean = 13.3818 ms`, `p99 = 15.6546 ms`, `max = 16.7096 ms`)
- **Hardware:** `OS: Windows-10-10.0.26300-SP0`, `Python: 3.10.0`, `CPU: 12th Gen Intel(R) Core(TM) i5-12450H` (`8` physical cores / `12` logical processors), `RAM: 15.65 GB`.

---

## 7. Implementation Checklist (Verified Against Code, Not README)

| Component | Status | Evidence in Codebase |
| --- | --- | --- |
| MLflow tracking | **Implemented** | `mlflow.db`, `mlartifacts/`, `ml/notebooks/06_mlflow_tracking.ipynb`, `ml/src/models/train_time_split.py`, `backend/app/services/mlflow_manager.py` (`BankGuard-Fraud-Detection` experiment: 3 legacy random-split runs + 3 new time-split runs) |
| MLflow model registry | **Implemented** | Registered models in `mlflow.db`: `BankGuard-Fraud-XGBoost` (v1, alias `production`, legacy 21-feature model) and `BankGuard-Fraud-TimeSplit` (v1, alias `champion`, new 13-feature Random Forest model) |
| FastAPI scoring endpoint | **Implemented** | `POST /api/v1/risk/score` (`backend/app/api/risk.py`); plus `POST /api/v1/simulator/transactions` (`backend/app/api/simulator.py`) |
| PostgreSQL persistence | **Implemented** | SQLAlchemy ORM models `customers`, `transactions`, `alerts`, `investigations` (`backend/app/models/*.py`), `backend/app/db/session.py`, `backend/app/db/init_db.py`, `backend/app/services/risk_service.py` (live server at `localhost:5432` not running during audit) |
| Alert API | **Implemented** | `POST /api/v1/alerts`, `GET /api/v1/alerts`, `GET /api/v1/alerts/{alert_id}` (`backend/app/api/alerts.py`) |
| Investigation API | **Implemented** | `POST /api/v1/investigations`, `GET /api/v1/investigations`, `GET /api/v1/investigations/{investigation_id}`, `PATCH /api/v1/investigations/{investigation_id}`, plus `/assign`, `/start`, `/notes`, `/resolve` (`backend/app/api/investigations.py`) |
| Drift monitoring | **Not implemented** | `Select-String` across `backend/`, `ml/`, `simulator/`, `tests/` for `drift\|monitor\|evidently\|psi\|ks_2samp\|kolmogorov` returned `0` matches; only real-time transaction WebSocket streaming and dashboard counts exist |
| Docker | **Not implemented** *(full stack)* / **Partial** *(Kafka only)* | Root `docker-compose.yml` is `0` bytes and no `Dockerfile` exists; only `docker/docker-compose.kafka.yml` (`apache/kafka:3.9.1`) exists |
| Tests | **Implemented** | `194 passed` via `pytest -q` across `tests/` and `simulator/test_simulator.py` (using SQLite/mocked fixtures) |

---

## 8. Raw Command Outputs (Selected Verification Logs)

### Phase 2 Training, Validation Tuning, Test Evaluation & MLflow Registration
```text
=== STEP 1 & 2: LOAD RAW DATA, DROP LEAKY FEATURES, CHRONOLOGICAL 70/15/15 SPLIT ===
Input features retained (9): ['step', 'type', 'amount', 'oldbalanceOrg', 'oldbalanceDest', 'amount_to_old_balance_ratio', 'amount_to_old_dest_balance_ratio', 'transaction_hour', 'transaction_day']
Leaky features removed (8): ['newbalanceOrig', 'newbalanceDest', 'isFlaggedFraud', 'balance_change_orig', 'balance_change_dest', 'balance_error_orig', 'balance_error_dest', 'amount_to_new_balance_ratio']
  TRAIN: rows=4,453,834 [0:4453834), pos=3,643 (0.081795%), bounds=step 1 (Sim Day 0, Hour 01) -> step 323 (Sim Day 13, Hour 11)
  VAL  : rows=954,393 [4453834:5408227), pos=562 (0.058886%), bounds=step 323 (Sim Day 13, Hour 11) -> step 378 (Sim Day 15, Hour 18)
  TEST : rows=954,393 [5408227:6362620), pos=4,008 (0.419953%), bounds=step 378 (Sim Day 15, Hour 18) -> step 743 (Sim Day 30, Hour 23)

--- LogisticRegression (Run: LogReg-TimeSplit-PreTx, run_id=34a5553f2a214da6961546ad5cd4e82f) ---
Best HP (tuned on Val PR-AUC): {'C': 1.0, 'class_weight': 'balanced'}
Decision threshold (chosen on Val F1): 0.999
Validation metrics: {'threshold': 0.999, 'precision': 0.25040650406504067, 'recall': 0.27402135231316727, 'f1': 0.2616822429906542, 'roc_auc': 0.9859360143668773, 'pr_auc': 0.20199123024453614, 'accuracy': 0.9990894736235492, 'tn': 953370, 'fp': 461, 'fn': 408, 'tp': 154}
Test metrics      : {'threshold': 0.999, 'precision': 0.779373368146214, 'recall': 0.29790419161676646, 'f1': 0.43104693140794226, 'roc_auc': 0.9801615026233145, 'pr_auc': 0.4532369637173709, 'accuracy': 0.996697377285877, 'tn': 950047, 'fp': 338, 'fn': 2814, 'tp': 1194}

--- RandomForest (Run: RandomForest-TimeSplit-PreTx, run_id=87d600664ca547f392d5858c1b9d2504) ---
Best HP (tuned on Val PR-AUC): {'n_estimators': 100, 'max_depth': 16, 'min_samples_leaf': 5, 'max_samples': 0.25, 'class_weight': 'balanced'}
Decision threshold (chosen on Val F1): 0.74
Validation metrics: {'threshold': 0.74, 'precision': 0.9432485322896281, 'recall': 0.8576512455516014, 'f1': 0.8984156570363467, 'roc_auc': 0.9999782148415908, 'pr_auc': 0.96612485274047, 'accuracy': 0.9998857912830459, 'tn': 953802, 'fp': 29, 'fn': 80, 'tp': 482}
Test metrics      : {'threshold': 0.74, 'precision': 0.9907701182578598, 'recall': 0.8570359281437125, 'f1': 0.9190635451505017, 'roc_auc': 0.9999788373662248, 'pr_auc': 0.9947335895049633, 'accuracy': 0.9993660892315849, 'tn': 950353, 'fp': 32, 'fn': 573, 'tp': 3435}

--- XGBoost (Run: XGBoost-TimeSplit-PreTx, run_id=255e682860344cae8ae0d2d6191a1554) ---
Best HP (tuned on Val PR-AUC): {'max_depth': 6, 'learning_rate': 0.1, 'n_estimators': 400, 'scale_pos_weight': 1.0, 'min_child_weight': 5, 'best_iteration': 128, 'effective_n_estimators': 129, 'val_pr_auc': 0.9161483927430563, 'fit_seconds': 73.2}
Decision threshold (chosen on Val F1): 0.43
Validation metrics: {'threshold': 0.43, 'precision': 0.9191321499013807, 'recall': 0.8291814946619217, 'f1': 0.8718428437792329, 'roc_auc': 0.999900755153284, 'pr_auc': 0.9161483927430563, 'accuracy': 0.9998564532640117, 'tn': 953790, 'fp': 41, 'fn': 96, 'tp': 466}
Test metrics      : {'threshold': 0.43, 'precision': 0.9781294964028777, 'recall': 0.8480538922155688, 'f1': 0.9084591741280236, 'roc_auc': 0.9998984561640567, 'pr_auc': 0.9786410473638355, 'accuracy': 0.9992822663200589, 'tn': 950309, 'fp': 76, 'fn': 609, 'tp': 3399}

Registered model 'BankGuard-Fraud-TimeSplit' version=1 with alias='champion' (from run_id=87d600664ca547f392d5858c1b9d2504, model_uri=models:/m-d2e83569454b4026b3fb6c302675df23)
```

### API Latency Benchmark
```text
=== HARDWARE INFO ===
OS: Windows-10-10.0.26300-SP0
Python: 3.10.0
CPU: 12th Gen Intel(R) Core(TM) i5-12450H
CPU physical cores: 8, logical: 12
RAM GB: 15.65

=== REAL HTTP IN-MEMORY ML SCORING (/api/v1/simulator/transactions, NO DB) ===
HTTP /api/v1/simulator/transactions (ML model only, no Postgres) (n=250 requests):
  min_ms : 11.8779
  mean_ms: 13.3818
  p50_ms : 13.3403
  p95_ms : 14.4910
  p99_ms : 15.6546
  max_ms : 16.7096

=== LIVE /api/v1/risk/score PROBE (WITH POSTGRESQL PERSISTENCE) ===
HTTP status: 500, body: {"detail":"Transaction scoring failed."}
LIVE_RISK_SCORE_LATENCY: NOT MEASURED (live PostgreSQL persistence unavailable)
```

---

## 9. Items Not Verified and Why

1. **Live PostgreSQL database schema & row counts & end-to-end `POST /api/v1/risk/score` HTTP latency:** Local PostgreSQL 18 at `localhost:5432` was not running (`pg_isready.exe -h localhost -p 5432` returned `localhost:5432 - no response`), so `POST /api/v1/risk/score` returned HTTP 500 and live PostgreSQL tables/queries could not be inspected. All PostgreSQL table definitions (`customers`, `transactions`, `alerts`, `investigations`) were verified via SQLAlchemy ORM code and tested via in-memory SQLite in `pytest`.
2. **Live Kafka broker integration:** `docker/docker-compose.kafka.yml` exists (`KAFKA_ENABLED=false` by default in `.env.example`), and Kafka tests in `tests/test_kafka_client.py` / `tests/test_kafka_schemas.py` use test doubles rather than a running broker.
3. **Frontend (`frontend/`) runtime & build verification:** Frontend build/E2E browser execution was not run (`npm run build` / browser UI tests were outside the audit/retrain scope).
4. **Live serving of the new 13-feature `BankGuard-Fraud-TimeSplit@champion` model in FastAPI:** Per the constraint not to alter existing pipeline contracts beyond adding code/report/MLflow runs, `simulator/preprocessing.py` (`engineered_preprocessor.pkl`) and `simulator/model_scoring.py` (`models:/BankGuard-Fraud-XGBoost@production`) were left unchanged so existing backend/simulator contracts and all 190 existing tests remain intact.
