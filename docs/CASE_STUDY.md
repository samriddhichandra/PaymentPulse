# PaymentPulse: Payment Reliability Case Study

*All figures come from a 10,000-transaction synthetic dataset (1–30 Nov 2026) generated with a fixed seed; reproduce with `python data/generate_data.py && python src/analytics.py`.*

## 1. Problem Statement
A payments platform processing UPI, cards, NetBanking and wallets sees a blended success rate that looks acceptable, but merchants and support report intermittent checkout failures and slow responses. The business needs to know **where** failures concentrate, **why**, and **what routing or operational changes** recover revenue.

## 2. Methodology
1. **Data**: 10,000 transactions across 40 merchants, 7 issuing banks and 5 payment methods (`data/transactions.csv`).
2. **SQL layer** (`sql/schema_and_rca.sql`): PostgreSQL DDL plus 7 queries using CTEs, window functions and `PERCENTILE_CONT` for success rate, bank×method matrix, merchant z-scores, Pareto, p50/p95 latency, time trends and a segmented RCA.
3. **Python layer** (`src/analytics.py`): independent pandas implementation; all SQL results are re-executed in DuckDB and cross-checked against pandas (7/7 checks pass; see `outputs/metrics.json`).
4. **Dashboard** (`app/streamlit_app.py`): interactive KPIs, bank×method heatmap, hourly trend, latency distribution, merchant anomaly table and RCA filter.

## 3. Key Findings

| KPI | Value |
|---|---|
| Transactions | 10,000 |
| **Success rate** | **94.28%** (572 failed) |
| GMV / failed value | ₹17,562,251 / ₹976,012 |
| Latency (successful txns) p50 / p95 | 612 ms / 1,738 ms |

1. **Headline hides pockets of failure.** Failure rate by method: UPI 5.94%, Credit Card 4.15%, Debit Card 5.33%, NetBanking 8.81%, Wallet 4.28%.
2. **Weakest vs strongest bank×method (≥100 txns)**: SBI (NetBanking) at 85.03% vs Paytm Wallet (Wallet) at 97.59%.
3. **Peak hours (18:00–21:00) underperform**: 91.32% success vs 95.36% off-peak, driven largely by the HDFC UPI spike diagnosed in Section 4.
4. **Failure Pareto** – the top reasons dominate:

| Failure reason | Count | Share | Cumulative |
|---|---|---|---|
| Timeout | 162 | 28.32% | 28.32% |
| Insufficient Funds | 162 | 28.32% | 56.64% |
| Gateway Error | 99 | 17.31% | 73.95% |
| Auth Declined | 85 | 14.86% | 88.81% |
| Bank Downtime | 64 | 11.19% | 100.0% |

5. **Merchant outlier**: M017 fails 27.21% of 272 transactions (peer median 4.95%, z = 5.69, flag **ANOMALY**), with 90.5% of its failures being Gateway Errors.
6. **Weekend card latency**: successful card transactions on Sat/Sun have p50 1,330 ms vs 879 ms on weekdays (+51.3%), and p95 2,383 ms vs 1,580 ms (+50.8%). The weekend/weekday p50 ratio grows from 1.29× in week 1 to 1.69× in week 4, i.e. a **drift**, not a constant offset.

## 4. Root Cause Diagnosis

| # | Symptom | Evidence | Diagnosis |
|---|---|---|---|
| 1 | HDFC UPI failures spike 18:00–21:00 | Failure rate **36.67%** vs 4.21% baseline (other banks, off-peak): **8.71× lift**. HDFC UPI off-peak is only 3.95% and other banks' UPI at peak is 3.6%. 85.5% of the spike's failures are Timeouts; p95 latency 12,547 ms. | Bank-specific capacity/throttling at HDFC's UPI endpoint under evening load. Not a platform-wide or time-of-day effect, since both controls are clean. |
| 2 | Merchant M017 gateway errors | 67 of 99 platform Gateway Errors (68%) come from one merchant; ~61 excess failures vs peer median. | Merchant-side gateway/integration misconfiguration (timeouts, credentials or routing rule). |
| 3 | Weekend card latency drift | Weekend uplift widens 1.29× → 1.69× over the month. | Progressive degradation in card processing on weekends, consistent with reduced weekend capacity or a growing queue/backlog at the card acquirer. |

**Size of prize (HDFC UPI peak):** 110 failed transactions in the window, of which ~97 are excess over baseline (~₹175,656 of value), and the window accounts for 36.2% of all UPI failures on only 3.0% of total traffic.

## 5. Recommendations
1. **Smart payment routing / retry for UPI**: when HDFC UPI timeouts exceed a rolling threshold (e.g. >10% over 5 min), fail over to an alternate PSP/acquirer or prompt collect→intent flow. Target: pull the 36.67% peak failure rate toward the 4.21% baseline, recovering ~97 transactions per month at current volumes.
2. **Bank health scoring with circuit breakers**: score bank×method success and p95 per 5-minute window (Q2/Q5 logic) and auto-shed traffic from degraded rails; alert on z-score > 3.
3. **Merchant config audit for M017**: fix gateway credentials/timeouts, add pre-go-live config checks and per-merchant Gateway Error alerts (>2% of attempts).
4. **Weekend capacity & SLA review with card acquirers**: add weekend p95 latency SLOs; pre-scale or reroute card traffic; track weekend/weekday latency ratio as a standing KPI.
5. **Reduce the soft-decline tail**: Insufficient Funds and Auth Declined are customer-side; use retries with alternative methods (UPI ↔ card) and smarter 3DS flows rather than platform fixes.
6. **Monitoring**: productionise the Streamlit/Power BI views with alerts on hourly bank×method failure rate and p95 latency.

## 6. Limitations
Synthetic data with injected anomalies and simplified behaviour (no retries, no user identity, one month). Real deployments should validate against retry-adjusted success rates and test routing changes with A/B holdouts.
