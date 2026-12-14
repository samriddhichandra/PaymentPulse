"""PaymentPulse dashboard: streamlit run app/streamlit_app.py"""
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

DATA = Path(__file__).resolve().parents[1] / "data" / "transactions.csv"
st.set_page_config(page_title="PaymentPulse", page_icon="💳", layout="wide")


@st.cache_data
def load() -> pd.DataFrame:
    df = pd.read_csv(DATA, parse_dates=["timestamp"])
    df["hour"] = df.timestamp.dt.hour
    df["date"] = df.timestamp.dt.date
    df["failed"] = df.status.eq("Failed")
    return df


def sr(d: pd.DataFrame) -> float:
    return 100 * (1 - d.failed.mean()) if len(d) else float("nan")


df = load()
with st.sidebar:
    st.header("Filters")
    lo, hi = df.date.min(), df.date.max()
    dr = st.date_input("Date range", (lo, hi), min_value=lo, max_value=hi)
    methods = st.multiselect("Payment method", sorted(df.payment_method.unique()), default=sorted(df.payment_method.unique()))
    banks = st.multiselect("Issuing bank", sorted(df.issuing_bank.unique()), default=sorted(df.issuing_bank.unique()))
    cats = st.multiselect("Merchant category", sorted(df.merchant_category.unique()), default=sorted(df.merchant_category.unique()))

start, end = (dr if len(dr) == 2 else (dr[0], dr[0]))
f = df[df.date.between(start, end) & df.payment_method.isin(methods) & df.issuing_bank.isin(banks) & df.merchant_category.isin(cats)]
if f.empty:
    st.warning("No data for the selected filters.")
    st.stop()
ok = f[~f.failed]

st.title("💳 PaymentPulse")
c = st.columns(5)
c[0].metric("Success rate", f"{sr(f):.2f}%")
c[1].metric("Total volume", f"{len(f):,} txns")
c[2].metric("GMV", f"₹{f.amount.sum() / 1e5:,.1f} L")
c[3].metric("Median latency", f"{ok.latency_ms.median():,.0f} ms")
c[4].metric("p95 latency", f"{ok.latency_ms.quantile(.95):,.0f} ms")

t1, t2, t3, t4 = st.tabs(["Performance", "Latency", "Merchants", "RCA explorer"])

with t1:
    a, b = st.columns(2)
    piv = f.groupby(["issuing_bank", "payment_method"]).failed.agg(lambda s: 100 * (1 - s.mean())).unstack()
    a.plotly_chart(px.imshow(piv, text_auto=".1f", color_continuous_scale="RdYlGn", aspect="auto",
                             labels=dict(color="Success %"), title="Success rate: bank × method"), width="stretch")
    h = f.groupby("hour").agg(txns=("txn_id", "count"), fail=("failed", "mean")).reset_index()
    h["success_rate"] = 100 * (1 - h.fail)
    fig = px.line(h, x="hour", y="success_rate", markers=True, title="Hourly success rate and volume")
    fig.add_bar(x=h.hour, y=h.txns, name="Volume", yaxis="y2", opacity=0.25)
    fig.update_layout(yaxis2=dict(overlaying="y", side="right", title="Txns", showgrid=False), xaxis=dict(dtick=2))
    b.plotly_chart(fig, width="stretch")
    p = f[f.failed].failure_reason.value_counts().reset_index()
    p.columns = ["failure_reason", "count"]
    p["cum_pct"] = 100 * p["count"].cumsum() / p["count"].sum()
    fp = px.bar(p, x="failure_reason", y="count", title="Failure Pareto")
    fp.add_scatter(x=p.failure_reason, y=p.cum_pct, name="Cumulative %", yaxis="y2", mode="lines+markers")
    fp.update_layout(yaxis2=dict(overlaying="y", side="right", range=[0, 105], title="Cum %"))
    st.plotly_chart(fp, width="stretch")

with t2:
    a, b = st.columns(2)
    a.plotly_chart(px.histogram(ok, x="latency_ms", color="payment_method", nbins=80, barmode="overlay",
                                opacity=0.6, title="Latency distribution (successful txns)"), width="stretch")
    b.plotly_chart(px.box(ok, x="payment_method", y="latency_ms", color="payment_method", points=False,
                          title="Latency by method"), width="stretch")
    ok2 = ok.assign(day_type=np.where(ok.timestamp.dt.dayofweek >= 5, "Weekend", "Weekday"))
    cw = ok2[ok2.payment_method.isin(["Credit Card", "Debit Card"])]
    cw = cw.groupby([cw.timestamp.dt.to_period("W").astype(str), "day_type"]).latency_ms.median().reset_index()
    st.plotly_chart(px.line(cw, x="timestamp", y="latency_ms", color="day_type", markers=True,
                            title="Card median latency: weekday vs weekend (drift)"), width="stretch")

with t3:
    m = f.groupby(["merchant_id", "merchant_category"]).agg(
        txns=("txn_id", "count"), failure_rate=("failed", lambda s: 100 * s.mean()),
        gateway_errors=("failure_reason", lambda s: (s == "Gateway Error").sum()),
        p95_ms=("latency_ms", lambda s: s.quantile(.95))).reset_index()
    big = m.txns >= 30
    mu, sd = m.loc[big, "failure_rate"].mean(), m.loc[big, "failure_rate"].std(ddof=0)
    m["z_score"] = np.where(big, (m.failure_rate - mu) / (sd or np.nan), np.nan)
    m["flag"] = np.select([m.z_score > 3, m.z_score > 2], ["ANOMALY", "WATCH"], "OK")
    st.dataframe(m.sort_values("z_score", ascending=False).round(2), width="stretch", hide_index=True)

with t4:
    st.caption("Compare a segment against everything else in the same payment method.")
    x, y, z = st.columns(3)
    bank = x.selectbox("Bank", sorted(df.issuing_bank.unique()), index=sorted(df.issuing_bank.unique()).index("HDFC"))
    meth = y.selectbox("Method", sorted(df.payment_method.unique()), index=sorted(df.payment_method.unique()).index("UPI"))
    hrs = z.slider("Hour window", 0, 23, (18, 20))
    base = df[df.payment_method == meth].copy()
    base["segment"] = np.where((base.issuing_bank == bank) & base.hour.between(*hrs), "Selected segment", "Rest of method")
    g = base.groupby("segment").agg(txns=("txn_id", "count"), failure_rate=("failed", lambda s: 100 * s.mean()),
                                    p95_ms=("latency_ms", lambda s: s.quantile(.95)))
    st.dataframe(g.round(2), width="stretch")
    a, b = st.columns(2)
    mix = base[base.failed].groupby(["segment", "failure_reason"]).size().reset_index(name="n")
    mix["share"] = 100 * mix.n / mix.groupby("segment").n.transform("sum")
    a.plotly_chart(px.bar(mix, x="failure_reason", y="share", color="segment", barmode="group",
                          title="Failure-reason mix (% of failures)"), width="stretch")
    base["bank_group"] = np.where(base.issuing_bank == bank, bank, "Other banks")
    hh = base.groupby(["hour", "bank_group"]).failed.mean().mul(100).reset_index()
    b.plotly_chart(px.line(hh, x="hour", y="failed", color="bank_group", markers=True,
                           labels={"failed": "Failure rate %"}, title=f"{meth}: {bank} vs other banks by hour"),
                   width="stretch")
