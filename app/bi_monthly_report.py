"""
    app/bi_monthly_report.py
    ------------------------
    Interactive BI Monthly Report Prototype (Case Part 3) built with Streamlit + Plotly.
    
    HOW TO RUN (from Anaconda Prompt / Windows Terminal inside C:\code\case):
        conda activate env_3  # <your_environment>
        cd C:\code\case
        streamlit run app/bi_monthly_report.py
            it automatically opens in the default browser ( Edge ).
            hwoever, since Edge has dark-background settings, to run it in Firefox, after running the conda command :
                paste this in the Firefox address bar :
                    http://localhost:8501/
                top-right : select : light theme.
    
    ARCHITECTURE:
      PostgreSQL `gold.v_monthly_bi_kpis` (or CSV fallback)
          -> src/03b_bi_charts.py (exact additive KPI math + Plotly figures)
          -> Streamlit interactive sidebar filters & controlling drill-down table
          
    cell-192
"""

import sys
from pathlib import Path
import streamlit as st

# Add C:\code\case\src to sys.path so we can import our shared chart module
APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from importlib import import_module
bi = import_module("03b_bi_charts")  # Standard import for numeric-prefixed Python module

# ---------------------------------------------------------------------
# 1. Page configuration & data loading (cached for snappy UI filtering)
# ---------------------------------------------------------------------
st.set_page_config(
    page_title="Nordstadt BI — Monatsbericht",
    layout="wide",
)

@st.cache_data(ttl=300)
def get_cached_data():
    return bi.load_monthly_bi_data(prefer_db=True)

df_raw, data_source = get_cached_data()
df_valid = df_raw[df_raw["discharge_ym"].notna() & df_raw["department_name"].notna()].copy()

# ---------------------------------------------------------------------
# 2. Sidebar Filters (Hospital, Fachabteilung, Month Range, Boundary Toggle)
# ---------------------------------------------------------------------
st.sidebar.header("Report Filters")
st.sidebar.caption(f"Source: {data_source}")

# Optional toggle to exclude boundary artifacts (Jan 2025 ramp-up & Sep 2026 billing lag)
exclude_boundary = st.sidebar.checkbox(
    "Exclude incomplete boundary months (2025-01 & 2026-09)",
    value=False,
    help="2025-01 has go-live discharge truncation; 2026-09 has 28.1% billing completion lag.",
)

all_months = sorted(df_valid["discharge_ym"].dropna().unique().tolist())
selected_range = st.sidebar.select_slider(
    "Discharge Month Range",
    options=all_months,
    value=(all_months[0], all_months[-1]),
)

all_hospitals = sorted(df_valid["clinic_name"].dropna().unique().tolist())
selected_hospitals = st.sidebar.multiselect(
    "Hospitals (Häuser)",
    options=all_hospitals,
    default=all_hospitals,
)

# Restrict department choices dynamically to selected hospitals
avail_depts = sorted(
    df_valid[df_valid["clinic_name"].isin(selected_hospitals)]["department_name"]
    .dropna()
    .unique()
    .tolist()
)
selected_depts = st.sidebar.multiselect(
    "Departments (Fachabteilungen)",
    options=avail_depts,
    default=avail_depts,
)

# Apply all active filters
mask = (
    (df_valid["discharge_ym"] >= selected_range[0])
    & (df_valid["discharge_ym"] <= selected_range[1])
    & (df_valid["clinic_name"].isin(selected_hospitals))
    & (df_valid["department_name"].isin(selected_depts))
)
if exclude_boundary:
    mask &= ~df_valid["discharge_ym"].isin(["2025-01", "2026-09"])

df_filt = df_valid[mask].copy()

# ---------------------------------------------------------------------
# 3. Main Dashboard Layout
# ---------------------------------------------------------------------
st.title("Klinikgruppe Nordstadt — Standard-Monatsbericht (BI Prototype)")
st.caption(
    "Completed inpatient DRG cases (entlassende Fachabteilung). "
    "All KPIs recomputed dynamically from additive numerators/denominators."
)

if df_filt.empty:
    st.warning("No cases match the current filter selection.")
    st.stop()

# Top KPI Cards
kpis = bi.compute_kpis_from_sums(df_filt)
c1, c2, c3, c4, c5, c6 = st.columns(6)
c1.metric("Fallzahl", f"{kpis['n_cases']:,}")
c2.metric("Case Mix Index (CMI)", f"{kpis['cmi']:.3f}")
c3.metric("Mean LOS", f"{kpis['avg_los']:.2f} d", delta=f"mVWD {kpis['avg_mvwd']:.2f} d", delta_color="off")
c4.metric("Verweildauer-Index", f"{kpis['los_index']:.3f}", delta=f"{(kpis['los_index'] - 1.0) * 100:+.1f}% vs DRG", delta_color="inverse")
c5.metric("Erlös / Fall", f"€{kpis['rev_per_case']:,.0f}")
c6.metric("Notfallquote", f"{kpis['emergency_pct']:.1f}%", delta=f"Billed {kpis['billed_pct']:.1f}%", delta_color="off")

st.divider()

# Interactive Tabs for Executive Overview, Monthly Trends & Controlling Table
tab_hosp, tab_trend, tab_dept, tab_table = st.tabs([
    "1. Hospital Benchmark",
    "2. Monthly Trend",
    "3. Specialty Benchmark",
    "4. Controlling Table",
])

with tab_hosp:
    st.plotly_chart(bi.make_hospital_benchmark_fig(df_filt), use_container_width=True)

with tab_trend:
    st.plotly_chart(bi.make_monthly_trend_fig(df_filt), use_container_width=True)

with tab_dept:
    st.plotly_chart(bi.make_dept_comparison_fig(df_filt), use_container_width=True)

with tab_table:
    tbl = bi.aggregate_by(df_filt, ["clinic_short_name", "department_name"]).sort_values(
        ["clinic_short_name", "n_cases"], ascending=[True, False]
    )
    st.dataframe(
        tbl[[
            "clinic_short_name", "department_name", "n_cases", "cmi",
            "avg_los", "drg_mvwd", "los_diff_days", "los_index",
            "rev_per_case", "emergency_pct", "billed_pct",
        ]],
        use_container_width=True,
        hide_index=True,
    )
