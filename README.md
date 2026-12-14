# PaymentPulse

Payment analytics case study: synthetic data → SQL RCA → pandas validation → Streamlit/Power BI.

```
data/generate_data.py     10k synthetic txns with 3 injected anomalies -> data/transactions.csv
sql/schema_and_rca.sql    PostgreSQL DDL + 7 analytical/RCA queries (CTEs, windows, PERCENTILE_CONT)
src/analytics.py          pandas analysis, DuckDB validation of the SQL, exports, renders docs/CASE_STUDY.md
app/streamlit_app.py      interactive dashboard
outputs/                  BI-ready CSVs + metrics.json (pre-generated)
docs/CASE_STUDY.md        executive report
```

## Run
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python data/generate_data.py      # optional: regenerate (seed=42, deterministic)
python src/analytics.py           # metrics + SQL validation + case study
streamlit run app/streamlit_app.py
```

## SQL on PostgreSQL
1. Run the DDL block at the top of `sql/schema_and_rca.sql` (creates `transactions` + indexes).
2. Load data: `\copy transactions FROM 'data/transactions.csv' CSV HEADER`
3. Run queries `-- [Q1]` … `-- [Q7]` (psql, pgAdmin, DBeaver). `src/analytics.py` already executes them end-to-end in DuckDB and checks them against pandas.

## Injected anomalies
1. **HDFC UPI** timeouts, 18:00–21:00 (~37% failure vs ~4% baseline)
2. **Merchant M017** gateway misconfiguration (Gateway Errors + latency)
3. **Weekend card latency** drift that widens through the month

## Power BI (alternative to Streamlit)
1. *Get Data → Text/CSV* → `data/transactions.csv`; in Power Query set `timestamp` = Date/Time, `amount` = Decimal, `latency_ms` = Whole number. Optionally also load the CSVs in `outputs/`.
2. Add columns/measures (DAX):
```DAX
Hour = HOUR(transactions[timestamp])
Is Weekend = IF(WEEKDAY(transactions[timestamp], 2) >= 6, "Weekend", "Weekday")
Txns = COUNTROWS(transactions)
Success Rate = DIVIDE(CALCULATE([Txns], transactions[status] = "Success"), [Txns])
GMV = SUM(transactions[amount])
P50 Latency = PERCENTILEX.INC(FILTER(transactions, transactions[status] = "Success"), transactions[latency_ms], 0.5)
P95 Latency = PERCENTILEX.INC(FILTER(transactions, transactions[status] = "Success"), transactions[latency_ms], 0.95)
```
3. Visuals: KPI cards (Success Rate, Txns, P50/P95); Matrix `issuing_bank` × `payment_method` with Success Rate + conditional formatting; line chart `Hour` vs Success Rate; Pareto (column + line) on `failure_reason`; table by `merchant_id`; slicers on method, bank, date.
