"""Idempotent trainer: loans.csv -> loans.db + stress_model.pkl (deterministic RF).

Resolves paths for BOTH the flat container layout (/app/*) and the local
package layout (<mcp_server>/*). Env overrides: LOANS_CSV, LOANS_DB,
STRESS_MODEL_PATH.
"""
from __future__ import annotations

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _first_existing(*paths: str | None) -> str | None:
    for p in paths:
        if p and os.path.exists(p):
            return p
    return None


def _resolve_csv() -> str | None:
    return _first_existing(
        os.environ.get("LOANS_CSV"),
        "/app/loans.csv",
        os.path.join(BASE_DIR, "loans.csv"),
    )


def _resolve_db(for_write: bool = False) -> str:
    found = _first_existing(
        os.environ.get("LOANS_DB"),
        "/app/loans.db",
        os.path.join(BASE_DIR, "loans.db"),
    )
    if found:
        return found
    # write target: prefer env, then /app if it exists (container), else local
    if os.environ.get("LOANS_DB"):
        return os.environ["LOANS_DB"]
    if os.path.isdir("/app"):
        return "/app/loans.db"
    return os.path.join(BASE_DIR, "loans.db")


def _resolve_model(for_write: bool = False) -> str:
    found = _first_existing(
        os.environ.get("STRESS_MODEL_PATH"),
        "/app/stress_model.pkl",
        os.path.join(BASE_DIR, "stress_model.pkl"),
    )
    if found:
        return found
    if os.environ.get("STRESS_MODEL_PATH"):
        return os.environ["STRESS_MODEL_PATH"]
    if os.path.isdir("/app"):
        return "/app/stress_model.pkl"
    return os.path.join(BASE_DIR, "stress_model.pkl")


def run(
    csv_path: str | None = None,
    db_path: str | None = None,
    model_path: str | None = None,
) -> dict:
    """Train the stress RF model and (re)build loans.db. Idempotent.

    Deterministic: fixed train_test_split + RandomForest seeds, so repeated
    runs on the same loans.csv produce the same model metrics. Safe to call
    on every container start. Resolves paths for BOTH layouts:

      * container (flat /app): /app/loans.csv, /app/loans.db, /app/stress_model.pkl
      * local (package): <mcp_server>/loans.csv, <mcp_server>/loans.db,
        <mcp_server>/stress_model.pkl

    Env overrides: LOANS_CSV, LOANS_DB, STRESS_MODEL_PATH.
    Returns a metrics dict (also printed).
    """
    import pandas as pd
    import sqlite3
    import joblib
    import numpy as np
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.preprocessing import LabelEncoder
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import accuracy_score

    csv = csv_path or _resolve_csv()
    db = db_path or _resolve_db(for_write=True)
    pkl = model_path or _resolve_model(for_write=True)
    if csv is None:
        raise FileNotFoundError(
            "loans.csv not found. Checked LOANS_CSV env, /app/loans.csv and "
            f"{os.path.join(BASE_DIR, 'loans.csv')}"
        )

    print(f"[Train] Loading loans.csv ({csv})...")
    df = pd.read_csv(csv)

    print(f"[Train] Building SQLite database ({db})...")
    conn = sqlite3.connect(db)
    try:
        df.to_sql("loans", conn, if_exists="replace", index=False)
        conn.commit()
    finally:
        conn.close()
    print(f"[Train] loans.db created with {len(df)} records")

    print("[Train] Training stress predictor...")
    df["employment_encoded"] = LabelEncoder().fit_transform(df["employment_type"])
    df["stress_encoded"] = (df["stress_level"] == "High").astype(int)

    features = [
        "age", "monthly_income", "loan_amount",
        "interest_rate", "tenure_years", "monthly_emi",
        "dependents", "credit_score", "employment_encoded"
    ]

    X = df[features]
    y = df["stress_encoded"]

    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)
    model = RandomForestClassifier(n_estimators=100, random_state=42)
    model.fit(X_train, y_train)

    accuracy = accuracy_score(y_test, model.predict(X_test))
    print(f"[Train] Model accuracy: {accuracy:.2%}")

    joblib.dump(model, pkl)
    print(f"[Train] stress_model.pkl saved ({pkl})")
    print("[Train] ✅ Setup complete!")
    return {
        "csv": csv,
        "db": db,
        "model": pkl,
        "records": int(len(df)),
        "accuracy": round(float(accuracy), 4),
    }


# Back-compat aliases: server.py (older revisions) calls run_ingestion().
run_ingestion = run
main = run

if __name__ == "__main__":
    run()