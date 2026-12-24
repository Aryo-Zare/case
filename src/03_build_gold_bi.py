
"""
    03_build_gold_bi.py
    -------------------
    PHASE 3 (Part A): Builds the Gold BI semantic layer in PostgreSQL, verifies
    integrity, prints Hospital/Month/Department benchmark tables, and saves a
    portable CSV snapshot (`outputs/gold_monthly_bi_kpis.csv`) for our Plotly &
    Streamlit dashboard fallback.
    
    =>  03_gold_monthly_bi.sql
    
    cell-190
"""

#%% Cell 1: Imports & connection
import sys
from pathlib import Path
import pandas as pd

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from db_utils import OUT_DIR, PROJECT_ROOT, get_engine, mirror_to_onedrive, run_sql_block

engine = get_engine()
SQL_BI_PATH = PROJECT_ROOT / "sql" / "03_gold_monthly_bi.sql"
OUT_DIR.mkdir(parents=True, exist_ok=True)

#%% Cell 2: Build Gold BI base table + monthly KPI view in PostgreSQL
for block in ["build_gold_bi_inpatient_case", "build_gold_v_monthly_bi_kpis"]:
    print(f"Running {block} ...")
    run_sql_block(engine, SQL_BI_PATH, block)

print("\nGold BI layer built successfully.")

#%% Cell 3: Run integrity & benchmark summary queries and save a text snapshot
checks = [
    ("BI LAYER INTEGRITY CHECK", "verify_gold_bi_integrity"),
    ("BENCHMARK BY HOSPITAL", "summary_by_hospital"),
    ("MONTHLY TREND (CLINIC GROUP)", "summary_by_month"),
    ("BENCHMARK BY HOSPITAL x DEPARTMENT", "summary_by_hospital_dept"),
]

lines = []
bi_summaries = {}

for title, block in checks:
    df = run_sql_block(engine, SQL_BI_PATH, block)
    bi_summaries[block] = df
    section = f"\n{'=' * 78}\n{title}\n{'=' * 78}\n{df.to_string(index=False)}"
    print(section)
    lines.append(section)

SUMMARY_PATH = OUT_DIR / "bi_gold_summary.txt"
SUMMARY_PATH.write_text("\n".join(lines), encoding="utf-8")
print(f"\nSaved BI summary report to: {SUMMARY_PATH}")

mirror_to_onedrive(SUMMARY_PATH)

#%% Cell 4: Export gold.v_monthly_bi_kpis to CSV snapshot (used as offline fallback by Streamlit)
df_monthly_bi = pd.read_sql("SELECT * FROM gold.v_monthly_bi_kpis", engine)
CSV_PATH = OUT_DIR / "gold_monthly_bi_kpis.csv"
df_monthly_bi.to_csv(CSV_PATH, index=False, encoding="utf-8")
print(f"Exported {len(df_monthly_bi)} monthly hospital x department rows to: {CSV_PATH}")

mirror_to_onedrive(CSV_PATH)

# Saved BI summary report to: C:\code\case\outputs\bi_gold_summary.txt
# Exported 418 monthly hospital x department rows to: C:\code\case\outputs\gold_monthly_bi_kpis.csv


# %%'

