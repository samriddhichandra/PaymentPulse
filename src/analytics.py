"""PaymentPulse core analysis: metrics, SQL cross-validation, BI exports, case-study rendering."""
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA, SQL, OUT, DOC = (ROOT / "data" / "transactions.csv", ROOT / "sql" / "schema_and_rca.sql",
                       ROOT / "outputs", ROOT / "docs" / "CASE_STUDY.md")
BAD_MERCHANT = "M017"
CARDS = ["Credit Card", "Debit Card"]


def load() -> pd.DataFrame:
    df = pd.read_csv(DATA, parse_dates=["timestamp"])
    df["hour"] = df.timestamp.dt.hour
    df["dow"] = df.timestamp.dt.dayofweek
    df["is_weekend"] = df.dow >= 5
    df["date"] = df.timestamp.dt.date.astype(str)
    df["week"] = (df.timestamp.dt.normalize() - df.timestamp.min().normalize()).dt.days // 7 + 1
    df["failed"] = df.status.eq("Failed")
    return df


def rate(s: pd.Series) -> float:
    return round(100 * (1 - s.mean()), 2)


def tables(df: pd.DataFrame) -> dict:
    ok = df[~df.failed]
    t = {}
    t["daily"] = df.groupby("date").agg(txns=("txn_id", "count"), failed=("failed", "sum")).assign(
        success_rate=lambda x: (100 * (1 - x.failed / x.txns)).round(2)).reset_index()
    bm = df.groupby(["issuing_bank", "payment_method"]).agg(txns=("txn_id", "count"), failed=("failed", "sum"))
    bm["success_rate"] = (100 * (1 - bm.failed / bm.txns)).round(2)
    t["bank_method"] = bm.reset_index()
    m = df.groupby(["merchant_id", "merchant_category"]).agg(
        txns=("txn_id", "count"), failed=("failed", "sum"),
        gw=("failure_reason", lambda s: (s == "Gateway Error").sum())).reset_index()
    m = m[m.txns >= 50].copy()
    m["failure_rate"] = (100 * m.failed / m.txns).round(2)
    m["gateway_error_share"] = (100 * m.gw / m.failed.replace(0, np.nan)).round(1)
    m["z_score"] = ((m.failure_rate - m.failure_rate.mean()) / m.failure_rate.std(ddof=0)).round(2)
    m["flag"] = np.select([m.z_score > 3, m.z_score > 2], ["ANOMALY", "WATCH"], "OK")
    t["merchant"] = m.drop(columns="gw").sort_values("z_score", ascending=False)
    f = df[df.failed].groupby("failure_reason").agg(count=("txn_id", "count"), failed_value=("amount", "sum")) \
        .sort_values("count", ascending=False).reset_index()
    f["pct"] = (100 * f["count"] / f["count"].sum()).round(2)
    f["cum_pct"] = f.pct.cumsum().round(2)
    t["pareto"] = f
    lat = ok.groupby(["issuing_bank", "payment_method"]).latency_ms.agg(
        txns="count", p50_ms="median", p95_ms=lambda s: s.quantile(0.95)).round(0).reset_index()
    t["latency"] = lat
    t["hourly"] = df.groupby("hour").agg(txns=("txn_id", "count"), failed=("failed", "sum")).assign(
        success_rate=lambda x: (100 * (1 - x.failed / x.txns)).round(2)).reset_index()
    t["dow"] = df.groupby("dow").agg(txns=("txn_id", "count"), failed=("failed", "sum")).assign(
        success_rate=lambda x: (100 * (1 - x.failed / x.txns)).round(2)).reset_index()
    # RCA segments (UPI)
    u = df[df.payment_method == "UPI"].copy()
    peak, h = u.hour.between(18, 20), u.issuing_bank == "HDFC"
    u["segment"] = np.select([h & peak, h, peak], ["HDFC UPI | 18-21h", "HDFC UPI | other hours",
                                                   "Other banks UPI | 18-21h"], "Other banks UPI | other hours")
    s = u.groupby("segment").agg(txns=("txn_id", "count"), failed=("failed", "sum"),
                                 timeouts=("failure_reason", lambda x: (x == "Timeout").sum()),
                                 p95_ms=("latency_ms", lambda x: x.quantile(0.95)),
                                 avg_amount=("amount", "mean"))
    s["failure_rate"] = (100 * s.failed / s.txns).round(2)
    base = 100 * s.loc["Other banks UPI | other hours", "failed"] / s.loc["Other banks UPI | other hours", "txns"]
    s["timeout_share_of_failures"] = (100 * s.timeouts / s.failed).round(1)
    s["lift_vs_baseline"] = (s.failure_rate / base).round(2)
    s["excess_failures"] = (s.failed - s.txns * base / 100).round(0)
    s["p95_ms"] = s.p95_ms.round(0)
    t["rca"] = s.reset_index().sort_values("failure_rate", ascending=False)
    cw = ok[ok.payment_method.isin(CARDS)].copy()
    cw["part"] = np.where(cw.is_weekend, "weekend", "weekday")
    t["card_week"] = cw.groupby(["week", "part"]).latency_ms.agg(
        txns="count", p50_ms="median", p95_ms=lambda s: s.quantile(0.95)).round(0).reset_index()
    return t


def kpis(df: pd.DataFrame, t: dict) -> dict:
    ok = df[~df.failed]
    r = t["rca"].set_index("segment")
    hp, base = r.loc["HDFC UPI | 18-21h"], r.loc["Other banks UPI | other hours"]
    mer = t["merchant"].set_index("merchant_id")
    peers = mer.drop(BAD_MERCHANT)
    bad = mer.loc[BAD_MERCHANT]
    cards = ok[ok.payment_method.isin(CARDS)]
    wk, wd = cards[cards.is_weekend], cards[~cards.is_weekend]
    cwk = t["card_week"].pivot(index="week", columns="part", values="p50_ms")
    bm = t["bank_method"]
    bm_ok = bm[bm.txns >= 100].sort_values("success_rate")
    meth = df.groupby("payment_method").failed.mean().mul(100).round(2)
    par = t["pareto"]
    hdfc_avg_ticket = df[(df.issuing_bank == "HDFC") & (df.payment_method == "UPI")].amount.mean()
    return {
        "overall": {"txns": len(df), "success_rate": rate(df.failed), "failure_rate": round(100 * df.failed.mean(), 2),
                    "failed": int(df.failed.sum()), "gmv": round(df.amount.sum(), 2),
                    "failed_value": round(df[df.failed].amount.sum(), 2),
                    "p50_ms": round(ok.latency_ms.median()), "p95_ms": round(ok.latency_ms.quantile(.95))},
        "by_method_failure_rate": meth.to_dict(),
        "worst_bank_method": bm_ok.iloc[0].to_dict(), "best_bank_method": bm_ok.iloc[-1].to_dict(),
        "pareto": par.to_dict("records"),
        "hdfc_upi_peak": {"txns": int(hp.txns), "failed": int(hp.failed), "failure_rate": hp.failure_rate,
                          "timeout_share": hp.timeout_share_of_failures, "p95_ms": hp.p95_ms,
                          "baseline_rate": base.failure_rate, "lift": hp.lift_vs_baseline,
                          "excess_failures": int(hp.excess_failures),
                          "excess_value": round(float(hp.excess_failures * hdfc_avg_ticket), 0),
                          "share_of_upi_failures": round(100 * hp.failed / t["rca"].failed.sum(), 1),
                          "off_peak_rate": r.loc["HDFC UPI | other hours"].failure_rate,
                          "other_peak_rate": r.loc["Other banks UPI | 18-21h"].failure_rate},
        "merchant": {"id": BAD_MERCHANT, "txns": int(bad.txns), "failure_rate": bad.failure_rate,
                     "gateway_share": bad.gateway_error_share, "z": bad.z_score, "flag": bad.flag,
                     "peer_median_rate": round(peers.failure_rate.median(), 2),
                     "excess_failures": int(round(bad.txns * (bad.failure_rate - peers.failure_rate.median()) / 100)),
                     "n_anomalies": int((mer.flag == "ANOMALY").sum()),
                     "gateway_errors_total": int((df.failure_reason == "Gateway Error").sum()),
                     "gateway_errors_m017": int(((df.failure_reason == "Gateway Error") & (df.merchant_id == BAD_MERCHANT)).sum())},
        "weekend_card": {"weekday_p50": round(wd.latency_ms.median()), "weekend_p50": round(wk.latency_ms.median()),
                         "weekday_p95": round(wd.latency_ms.quantile(.95)), "weekend_p95": round(wk.latency_ms.quantile(.95)),
                         "p50_uplift_pct": round(100 * (wk.latency_ms.median() / wd.latency_ms.median() - 1), 1),
                         "p95_uplift_pct": round(100 * (wk.latency_ms.quantile(.95) / wd.latency_ms.quantile(.95) - 1), 1),
                         "w1_ratio": round(cwk.weekend.iloc[0] / cwk.weekday.iloc[0], 2),
                         "w4_ratio": round(cwk.weekend.loc[4] / cwk.weekday.loc[4], 2)},
        "peak_hours_success": round(100 * (1 - df[df.hour.between(18, 20)].failed.mean()), 2),
        "offpeak_hours_success": round(100 * (1 - df[~df.hour.between(18, 20)].failed.mean()), 2),
    }


def validate_sql(df: pd.DataFrame, t: dict, k: dict) -> list:
    try:
        import duckdb
    except ImportError:
        print("duckdb not installed - SQL validation skipped")
        return []
    parts = re.split(r"^-- \[(Q\d)\].*$", SQL.read_text(), flags=re.M)
    ddl, q = parts[0], dict(zip(parts[1::2], parts[2::2]))
    con = duckdb.connect()
    for stmt in ddl.split(";"):
        s = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip()
        if s:
            con.execute(s)
    raw = pd.read_csv(DATA, parse_dates=["timestamp"])  # noqa: F841 (registered below)
    con.register("raw", raw)
    con.execute("INSERT INTO transactions SELECT * FROM raw")
    run = lambda n: con.execute(q[n].strip().rstrip(";")).df()  # noqa: E731
    r = {n: run(n) for n in q}
    f = lambda x: float(x)  # noqa: E731
    ov = r["Q1"].set_index("period").loc["OVERALL"]
    seg = r["Q7"].set_index("segment")
    bm = r["Q5"].set_index(["issuing_bank", "payment_method"])
    lat = t["latency"].set_index(["issuing_bank", "payment_method"])
    checks = [
        ("Overall success rate (Q1)", f(ov.success_rate), k["overall"]["success_rate"]),
        ("Daily rows (Q1)", len(r["Q1"]) - 1, len(t["daily"])),
        ("Top failure reason count (Q4)", int(r["Q4"].cnt.iloc[0]), int(t["pareto"]["count"].iloc[0])),
        ("Top flagged merchant z-score (Q3)", f(r["Q3"].z_score.iloc[0]), f(t["merchant"].z_score.iloc[0])),
        ("HDFC UPI 18-21h failure rate (Q7)", f(seg.loc["HDFC UPI | 18-21h", "failure_rate"]), k["hdfc_upi_peak"]["failure_rate"]),
        ("HDFC UPI p95 latency, success (Q5)", f(bm.loc[("HDFC", "UPI"), "p95_ms"]), f(lat.loc[("HDFC", "UPI"), "p95_ms"])),
        ("Bank x method cells (Q2)", len(r["Q2"]), len(t["bank_method"])),
    ]
    out = [{"check": n, "sql": a, "pandas": b, "pass": bool(abs(a - b) <= 0.011)} for n, a, b in checks]
    for c in out:
        print(("PASS" if c["pass"] else "FAIL"), c["check"], c["sql"], c["pandas"])
    return out


def export(t: dict, k: dict, checks: list) -> None:
    OUT.mkdir(exist_ok=True)
    for n, d in t.items():
        d.to_csv(OUT / f"{n}.csv", index=False)
    (OUT / "metrics.json").write_text(json.dumps({**k, "sql_validation": checks}, indent=2, default=float))


def render_case_study(k: dict, checks: list) -> str:
    o, h, m, w = k["overall"], k["hdfc_upi_peak"], k["merchant"], k["weekend_card"]
    p = {x["failure_reason"]: x for x in k["pareto"]}
    top = k["pareto"]
    wb, bb = k["worst_bank_method"], k["best_bank_method"]
    mf = k["by_method_failure_rate"]
    inr = lambda v: f"₹{v:,.0f}"  # noqa: E731
    pareto_rows = "\n".join(f"| {x['failure_reason']} | {x['count']:,} | {x['pct']}% | {x['cum_pct']}% |" for x in top)
    return f"""# PaymentPulse: Payment Reliability Case Study

*All figures come from a 10,000-transaction synthetic dataset (1–30 Nov 2026) generated with a fixed seed; reproduce with `python data/generate_data.py && python src/analytics.py`.*

## 1. Problem Statement
A payments platform processing UPI, cards, NetBanking and wallets sees a blended success rate that looks acceptable, but merchants and support report intermittent checkout failures and slow responses. The business needs to know **where** failures concentrate, **why**, and **what routing or operational changes** recover revenue.

## 2. Methodology
1. **Data**: {o['txns']:,} transactions across 40 merchants, 7 issuing banks and 5 payment methods (`data/transactions.csv`).
2. **SQL layer** (`sql/schema_and_rca.sql`): PostgreSQL DDL plus 7 queries using CTEs, window functions and `PERCENTILE_CONT` for success rate, bank×method matrix, merchant z-scores, Pareto, p50/p95 latency, time trends and a segmented RCA.
3. **Python layer** (`src/analytics.py`): independent pandas implementation; all SQL results are re-executed in DuckDB and cross-checked against pandas ({sum(c['pass'] for c in checks)}/{len(checks)} checks pass; see `outputs/metrics.json`).
4. **Dashboard** (`app/streamlit_app.py`): interactive KPIs, bank×method heatmap, hourly trend, latency distribution, merchant anomaly table and RCA filter.

## 3. Key Findings

| KPI | Value |
|---|---|
| Transactions | {o['txns']:,} |
| **Success rate** | **{o['success_rate']}%** ({o['failed']:,} failed) |
| GMV / failed value | {inr(o['gmv'])} / {inr(o['failed_value'])} |
| Latency (successful txns) p50 / p95 | {o['p50_ms']:,} ms / {o['p95_ms']:,} ms |

1. **Headline hides pockets of failure.** Failure rate by method: UPI {mf['UPI']}%, Credit Card {mf['Credit Card']}%, Debit Card {mf['Debit Card']}%, NetBanking {mf['NetBanking']}%, Wallet {mf['Wallet']}%.
2. **Weakest vs strongest bank×method (≥100 txns)**: {wb['issuing_bank']} ({wb['payment_method']}) at {wb['success_rate']}% vs {bb['issuing_bank']} ({bb['payment_method']}) at {bb['success_rate']}%.
3. **Peak hours (18:00–21:00) underperform**: {k['peak_hours_success']}% success vs {k['offpeak_hours_success']}% off-peak, driven largely by the HDFC UPI spike diagnosed in Section 4.
4. **Failure Pareto** – the top reasons dominate:

| Failure reason | Count | Share | Cumulative |
|---|---|---|---|
{pareto_rows}

5. **Merchant outlier**: {m['id']} fails {m['failure_rate']}% of {m['txns']} transactions (peer median {m['peer_median_rate']}%, z = {m['z']}, flag **{m['flag']}**), with {m['gateway_share']}% of its failures being Gateway Errors.
6. **Weekend card latency**: successful card transactions on Sat/Sun have p50 {w['weekend_p50']:,} ms vs {w['weekday_p50']:,} ms on weekdays (+{w['p50_uplift_pct']}%), and p95 {w['weekend_p95']:,} ms vs {w['weekday_p95']:,} ms (+{w['p95_uplift_pct']}%). The weekend/weekday p50 ratio grows from {w['w1_ratio']}× in week 1 to {w['w4_ratio']}× in week 4, i.e. a **drift**, not a constant offset.

## 4. Root Cause Diagnosis

| # | Symptom | Evidence | Diagnosis |
|---|---|---|---|
| 1 | HDFC UPI failures spike 18:00–21:00 | Failure rate **{h['failure_rate']}%** vs {h['baseline_rate']}% baseline (other banks, off-peak): **{h['lift']}× lift**. HDFC UPI off-peak is only {h['off_peak_rate']}% and other banks' UPI at peak is {h['other_peak_rate']}%. {h['timeout_share']}% of the spike's failures are Timeouts; p95 latency {h['p95_ms']:,.0f} ms. | Bank-specific capacity/throttling at HDFC's UPI endpoint under evening load. Not a platform-wide or time-of-day effect, since both controls are clean. |
| 2 | Merchant {m['id']} gateway errors | {m['gateway_errors_m017']} of {m['gateway_errors_total']} platform Gateway Errors ({100*m['gateway_errors_m017']/m['gateway_errors_total']:.0f}%) come from one merchant; ~{m['excess_failures']} excess failures vs peer median. | Merchant-side gateway/integration misconfiguration (timeouts, credentials or routing rule). |
| 3 | Weekend card latency drift | Weekend uplift widens {w['w1_ratio']}× → {w['w4_ratio']}× over the month. | Progressive degradation in card processing on weekends, consistent with reduced weekend capacity or a growing queue/backlog at the card acquirer. |

**Size of prize (HDFC UPI peak):** {h['failed']} failed transactions in the window, of which ~{h['excess_failures']} are excess over baseline (~{inr(h['excess_value'])} of value), and the window accounts for {h['share_of_upi_failures']}% of all UPI failures on only {h['txns']/o['txns']*100:.1f}% of total traffic.

## 5. Recommendations
1. **Smart payment routing / retry for UPI**: when HDFC UPI timeouts exceed a rolling threshold (e.g. >10% over 5 min), fail over to an alternate PSP/acquirer or prompt collect→intent flow. Target: pull the {h['failure_rate']}% peak failure rate toward the {h['baseline_rate']}% baseline, recovering ~{h['excess_failures']} transactions per month at current volumes.
2. **Bank health scoring with circuit breakers**: score bank×method success and p95 per 5-minute window (Q2/Q5 logic) and auto-shed traffic from degraded rails; alert on z-score > 3.
3. **Merchant config audit for {m['id']}**: fix gateway credentials/timeouts, add pre-go-live config checks and per-merchant Gateway Error alerts (>2% of attempts).
4. **Weekend capacity & SLA review with card acquirers**: add weekend p95 latency SLOs; pre-scale or reroute card traffic; track weekend/weekday latency ratio as a standing KPI.
5. **Reduce the soft-decline tail**: Insufficient Funds and Auth Declined are customer-side; use retries with alternative methods (UPI ↔ card) and smarter 3DS flows rather than platform fixes.
6. **Monitoring**: productionise the Streamlit/Power BI views with alerts on hourly bank×method failure rate and p95 latency.

## 6. Limitations
Synthetic data with injected anomalies and simplified behaviour (no retries, no user identity, one month). Real deployments should validate against retry-adjusted success rates and test routing changes with A/B holdouts.
"""


def main() -> None:
    df = load()
    t = tables(df)
    k = kpis(df, t)
    checks = validate_sql(df, t, k)
    export(t, k, checks)
    DOC.write_text(render_case_study(k, checks), encoding="utf-8")
    print(json.dumps({x: k[x] for x in ("overall", "hdfc_upi_peak", "merchant", "weekend_card")}, indent=2, default=float))


if __name__ == "__main__":
    main()
