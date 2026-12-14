"""Generate synthetic PaymentPulse transactions with three injected anomalies.

A1: HDFC UPI timeout spike, 18:00-21:00 (hours 18,19,20)
A2: Merchant M017 gateway misconfiguration (Gateway Error + latency)
A3: Weekend card (Credit/Debit) latency drift that worsens through the month
"""
from pathlib import Path

import numpy as np
import pandas as pd

SEED, N, DAYS = 42, 10_000, 30
START = pd.Timestamp("2026-11-01")
OUT = Path(__file__).parent / "transactions.csv"

METHODS = ["UPI", "Credit Card", "Debit Card", "NetBanking", "Wallet"]
METHOD_P = [0.52, 0.14, 0.18, 0.09, 0.07]
BANKS = ["HDFC", "ICICI", "SBI", "Axis", "Kotak", "Yes Bank", "PNB"]
BANK_P = [0.22, 0.20, 0.20, 0.14, 0.10, 0.08, 0.06]
WALLETS = ["Paytm Wallet", "PhonePe Wallet", "Amazon Pay"]
CATEGORIES = ["E-commerce", "Food Delivery", "Travel", "Utilities", "Gaming", "Groceries", "Fintech"]
CAT_MEDIAN = {"E-commerce": 1400, "Food Delivery": 380, "Travel": 5200, "Utilities": 900,
              "Gaming": 450, "Groceries": 650, "Fintech": 2500}
BASE_FAIL = {"UPI": 0.030, "Credit Card": 0.045, "Debit Card": 0.050, "NetBanking": 0.070, "Wallet": 0.025}
BANK_ADD = {"PNB": 0.020, "Yes Bank": 0.015, "SBI": 0.010}
LAT_MEDIAN = {"UPI": 450, "Credit Card": 900, "Debit Card": 850, "NetBanking": 1300, "Wallet": 400}
REASONS = ["Insufficient Funds", "Auth Declined", "Bank Downtime", "Timeout", "Gateway Error"]
REASON_P = [0.38, 0.22, 0.14, 0.16, 0.10]
HOUR_W = np.array([1, 1, 1, 1, 1, 1, 2, 3, 4, 5, 6, 7, 8, 8, 7, 6, 6, 7, 10, 11, 11, 9, 5, 3], float)
BAD_MERCHANT = "M017"


def generate() -> pd.DataFrame:
    rng = np.random.default_rng(SEED)

    mids = [f"M{i:03d}" for i in range(1, 41)]
    mcat = dict(zip(mids, rng.choice(CATEGORIES, len(mids))))
    mw = rng.dirichlet(np.full(len(mids), 2.0))
    mw[mids.index(BAD_MERCHANT)] = max(mw[mids.index(BAD_MERCHANT)], 0.03)
    merchant = rng.choice(mids, N, p=mw / mw.sum())

    day_dow = (START + pd.to_timedelta(np.arange(DAYS), "D")).dayofweek
    dw = np.where(day_dow >= 5, 1.15, 1.0)
    day = rng.choice(DAYS, N, p=dw / dw.sum())
    hour = rng.choice(24, N, p=HOUR_W / HOUR_W.sum())
    ts = START + pd.to_timedelta(day, "D") + pd.to_timedelta(hour * 3600 + rng.integers(0, 3600, N), "s")

    method = rng.choice(METHODS, N, p=METHOD_P)
    bank = rng.choice(BANKS, N, p=BANK_P).astype(object)
    wal = method == "Wallet"
    bank[wal] = rng.choice(WALLETS, wal.sum())
    category = np.array([mcat[m] for m in merchant])

    amount = np.exp(np.log([CAT_MEDIAN[c] for c in category]) + 0.9 * rng.standard_normal(N))
    amount = np.clip(amount, 10, 75_000).round(2)

    dow = ts.dayofweek.to_numpy()
    a1 = (bank == "HDFC") & (method == "UPI") & (hour >= 18) & (hour < 21)
    a2 = merchant == BAD_MERCHANT
    card = np.isin(method, ["Credit Card", "Debit Card"])
    a3 = card & (dow >= 5)

    p = np.array([BASE_FAIL[m] for m in method]) + np.array([BANK_ADD.get(b, 0.0) for b in bank])
    p = np.where(a1, 0.38, p)
    p = np.where(a2, p + 0.20, p)
    failed = rng.random(N) < p

    reason = rng.choice(REASONS, N, p=REASON_P).astype(object)
    reason[a1 & (rng.random(N) < 0.85)] = "Timeout"
    reason[a1 & (reason != "Timeout")] = "Bank Downtime"
    reason[a2 & (rng.random(N) < 0.90)] = "Gateway Error"
    reason[~failed] = None

    lat = np.array([LAT_MEDIAN[m] for m in method]) * np.exp(0.35 * rng.standard_normal(N))
    lat = np.where(a3, lat * (1.25 + 0.5 * day / DAYS), lat)
    lat = np.where(a1, lat * 1.6, lat)
    lat = np.where(a2, lat * 1.4, lat)
    lat = np.where(failed, lat * 1.2, lat)
    to = failed & (reason == "Timeout")
    lat = np.where(to, np.clip(10_000 + 2_000 * rng.standard_normal(N), 6_000, None), lat)

    df = pd.DataFrame({
        "timestamp": ts, "merchant_id": merchant, "merchant_category": category,
        "payment_method": method, "issuing_bank": bank, "amount": amount,
        "status": np.where(failed, "Failed", "Success"), "failure_reason": reason,
        "latency_ms": np.maximum(lat, 50).round().astype(int),
    }).sort_values("timestamp", ignore_index=True)
    df.insert(0, "txn_id", [f"TXN{100000 + i}" for i in range(len(df))])
    return df


if __name__ == "__main__":
    d = generate()
    d.to_csv(OUT, index=False)
    print(f"Wrote {len(d):,} rows -> {OUT}")
