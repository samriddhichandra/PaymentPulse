-- PaymentPulse | PostgreSQL-compatible DDL + analytical & RCA queries
-- Load (psql):  \copy transactions FROM 'data/transactions.csv' CSV HEADER
-- Note: CSV column `timestamp` is stored as `txn_ts` (COPY maps by position).

DROP TABLE IF EXISTS transactions;
CREATE TABLE transactions (
    txn_id            VARCHAR(20) PRIMARY KEY,
    txn_ts            TIMESTAMP     NOT NULL,
    merchant_id       VARCHAR(10)   NOT NULL,
    merchant_category VARCHAR(30)   NOT NULL,
    payment_method    VARCHAR(20)   NOT NULL CHECK (payment_method IN ('UPI','Credit Card','Debit Card','NetBanking','Wallet')),
    issuing_bank      VARCHAR(30)   NOT NULL,
    amount            NUMERIC(12,2) NOT NULL CHECK (amount > 0),
    status            VARCHAR(10)   NOT NULL CHECK (status IN ('Success','Failed')),
    failure_reason    VARCHAR(30)   CHECK (failure_reason IN ('Timeout','Insufficient Funds','Bank Downtime','Auth Declined','Gateway Error')),
    latency_ms        INTEGER       NOT NULL CHECK (latency_ms >= 0),
    CHECK ((status = 'Success') = (failure_reason IS NULL))
);
CREATE INDEX idx_txn_ts ON transactions (txn_ts);
CREATE INDEX idx_txn_bank_method ON transactions (issuing_bank, payment_method);
CREATE INDEX idx_txn_merchant ON transactions (merchant_id);

-- [Q1] Overall & daily success/failure rate with 7-day moving average and day-over-day delta
SELECT * FROM (
    WITH daily AS (
        SELECT CAST(txn_ts AS DATE) AS d,
               COUNT(*) AS txns,
               COUNT(*) FILTER (WHERE status = 'Failed') AS failed
        FROM transactions GROUP BY 1
    ), rated AS (
        SELECT d, txns, failed, 100.0 * (txns - failed) / txns AS success_rate FROM daily
    )
    SELECT CAST(d AS VARCHAR) AS period, txns, failed,
           ROUND(success_rate::numeric, 2) AS success_rate,
           ROUND((100 - success_rate)::numeric, 2) AS failure_rate,
           ROUND((AVG(success_rate) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW))::numeric, 2) AS success_rate_7d_ma,
           ROUND((success_rate - LAG(success_rate) OVER (ORDER BY d))::numeric, 2) AS dod_change_pp
    FROM rated
    UNION ALL
    SELECT 'OVERALL', SUM(txns), SUM(failed),
           ROUND((100.0 * (SUM(txns) - SUM(failed)) / SUM(txns))::numeric, 2),
           ROUND((100.0 * SUM(failed) / SUM(txns))::numeric, 2), NULL, NULL
    FROM daily
) t ORDER BY (period = 'OVERALL'), period;

-- [Q2] Bank x payment-method performance matrix, ranked within method
WITH m AS (
    SELECT issuing_bank, payment_method, COUNT(*) AS txns,
           COUNT(*) FILTER (WHERE status = 'Failed') AS failed,
           100.0 * COUNT(*) FILTER (WHERE status = 'Success') / COUNT(*) AS success_rate
    FROM transactions GROUP BY 1, 2
)
SELECT issuing_bank, payment_method, txns, failed,
       ROUND(success_rate::numeric, 2) AS success_rate,
       ROUND((success_rate - 100.0 * SUM(txns - failed) OVER (PARTITION BY payment_method)
                           / SUM(txns) OVER (PARTITION BY payment_method))::numeric, 2) AS delta_vs_method_avg_pp,
       RANK() OVER (PARTITION BY payment_method ORDER BY success_rate DESC) AS rank_in_method
FROM m ORDER BY payment_method, rank_in_method;

-- [Q3] Merchant comparison with z-score anomaly detection (merchants with >= 50 txns)
WITH mm AS (
    SELECT merchant_id, merchant_category, COUNT(*) AS txns,
           COUNT(*) FILTER (WHERE status = 'Failed') AS failed,
           COUNT(*) FILTER (WHERE failure_reason = 'Gateway Error') AS gw_errors
    FROM transactions GROUP BY 1, 2
), rates AS (
    SELECT *, 100.0 * failed / txns AS fail_rate,
           100.0 * gw_errors / NULLIF(failed, 0) AS gw_share
    FROM mm WHERE txns >= 50
), scored AS (
    SELECT *, (fail_rate - AVG(fail_rate) OVER ()) / NULLIF(STDDEV_POP(fail_rate) OVER (), 0) AS z
    FROM rates
)
SELECT merchant_id, merchant_category, txns, failed,
       ROUND(fail_rate::numeric, 2) AS failure_rate,
       ROUND(gw_share::numeric, 1) AS gateway_error_share,
       ROUND(z::numeric, 2) AS z_score,
       CASE WHEN z > 3 THEN 'ANOMALY' WHEN z > 2 THEN 'WATCH' ELSE 'OK' END AS flag
FROM scored ORDER BY z DESC;

-- [Q4] Failure reason breakdown & Pareto (cumulative share, 80% cut-off)
WITH f AS (
    SELECT failure_reason, COUNT(*) AS cnt, SUM(amount) AS failed_value
    FROM transactions WHERE status = 'Failed' GROUP BY 1
), p AS (
    SELECT failure_reason, cnt, failed_value,
           100.0 * cnt / SUM(cnt) OVER () AS pct,
           100.0 * SUM(cnt) OVER (ORDER BY cnt DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) / SUM(cnt) OVER () AS cum_pct,
           100.0 * SUM(cnt) OVER (ORDER BY cnt DESC ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) / SUM(cnt) OVER () AS prev_cum_pct
    FROM f
)
SELECT failure_reason, cnt, ROUND(pct::numeric, 2) AS pct, ROUND(cum_pct::numeric, 2) AS cum_pct,
       ROUND(failed_value::numeric, 0) AS failed_value,
       CASE WHEN COALESCE(prev_cum_pct, 0) < 80 THEN 'VITAL FEW' ELSE 'TRIVIAL MANY' END AS pareto_class
FROM p ORDER BY cnt DESC;

-- [Q5] Median (p50) and p95 latency by bank x method (successful txns), ranked by p95 within method
WITH l AS (
    SELECT issuing_bank, payment_method, COUNT(*) AS txns,
           PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY latency_ms) AS p50,
           PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95
    FROM transactions WHERE status = 'Success' GROUP BY 1, 2
)
SELECT issuing_bank, payment_method, txns,
       ROUND(p50::numeric, 0) AS p50_ms, ROUND(p95::numeric, 0) AS p95_ms,
       ROUND((p95 / p50)::numeric, 2) AS tail_ratio,
       RANK() OVER (PARTITION BY payment_method ORDER BY p95 DESC) AS slowest_rank_in_method
FROM l ORDER BY payment_method, slowest_rank_in_method;

-- [Q6] Hourly, day-of-week and card weekend-vs-weekday weekly latency trend
WITH t AS (
    SELECT status, latency_ms, payment_method,
           EXTRACT(HOUR FROM txn_ts)::int AS hr,
           EXTRACT(ISODOW FROM txn_ts)::int AS dow,
           FLOOR((CAST(txn_ts AS DATE) - DATE '2026-11-01') / 7.0)::int + 1 AS wk
    FROM transactions
), x AS (
    SELECT 'hour' AS grain, LPAD(CAST(hr AS VARCHAR), 2, '0') AS bucket, status, latency_ms FROM t
    UNION ALL
    SELECT 'day_of_week', CAST(dow AS VARCHAR) || '-' ||
           CASE dow WHEN 1 THEN 'Mon' WHEN 2 THEN 'Tue' WHEN 3 THEN 'Wed' WHEN 4 THEN 'Thu'
                    WHEN 5 THEN 'Fri' WHEN 6 THEN 'Sat' ELSE 'Sun' END, status, latency_ms FROM t
    UNION ALL
    SELECT 'card_latency_week', 'W' || CAST(wk AS VARCHAR) || ' ' || CASE WHEN dow >= 6 THEN 'weekend' ELSE 'weekday' END,
           status, latency_ms FROM t WHERE payment_method IN ('Credit Card', 'Debit Card')
), s AS (
    SELECT grain, bucket, COUNT(*) AS txns,
           100.0 * COUNT(*) FILTER (WHERE status = 'Success') / COUNT(*) AS success_rate,
           PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'Success') AS p50,
           PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'Success') AS p95
    FROM x GROUP BY 1, 2
)
SELECT grain, bucket, txns, ROUND(success_rate::numeric, 2) AS success_rate,
       ROUND(p50::numeric, 0) AS p50_ms, ROUND(p95::numeric, 0) AS p95_ms,
       ROUND((success_rate - AVG(success_rate) OVER (PARTITION BY grain))::numeric, 2) AS vs_grain_avg_pp
FROM s ORDER BY grain, bucket;

-- [Q7] RCA: isolate HDFC UPI failure spike at peak hours (18:00-21:00) vs control segments
WITH upi AS (
    SELECT status, failure_reason, latency_ms, amount,
           CASE WHEN issuing_bank = 'HDFC' AND EXTRACT(HOUR FROM txn_ts) BETWEEN 18 AND 20 THEN 'HDFC UPI | 18-21h'
                WHEN issuing_bank = 'HDFC' THEN 'HDFC UPI | other hours'
                WHEN EXTRACT(HOUR FROM txn_ts) BETWEEN 18 AND 20 THEN 'Other banks UPI | 18-21h'
                ELSE 'Other banks UPI | other hours' END AS segment
    FROM transactions WHERE payment_method = 'UPI'
), seg AS (
    SELECT segment, COUNT(*) AS txns,
           COUNT(*) FILTER (WHERE status = 'Failed') AS failed,
           COUNT(*) FILTER (WHERE failure_reason = 'Timeout') AS timeouts,
           AVG(amount) AS avg_amount,
           PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95
    FROM upi GROUP BY 1
), base AS (
    SELECT 100.0 * failed / txns AS base_rate FROM seg WHERE segment = 'Other banks UPI | other hours'
)
SELECT s.segment, s.txns, s.failed,
       ROUND((100.0 * s.failed / s.txns)::numeric, 2) AS failure_rate,
       ROUND((100.0 * s.timeouts / NULLIF(s.failed, 0))::numeric, 1) AS timeout_share_of_failures,
       ROUND(s.p95::numeric, 0) AS p95_ms,
       ROUND(((100.0 * s.failed / s.txns) / base.base_rate)::numeric, 2) AS lift_vs_baseline,
       ROUND((s.failed - s.txns * base.base_rate / 100.0)::numeric, 0) AS excess_failures,
       ROUND((100.0 * s.failed / SUM(s.failed) OVER ())::numeric, 1) AS share_of_upi_failures
FROM seg s CROSS JOIN base ORDER BY failure_rate DESC;
