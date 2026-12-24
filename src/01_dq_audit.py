"""
    01_dq_audit.py
    --------------
    PHASE 1: Automated Data Quality Audit (Case Part 2 — Pre-Integration Profiling)
    
    PURPOSE:
      Executes all 28 read-only SQL checks stored in sql/00_dq_audit.sql against
      our untouched bronze_* tables in PostgreSQL.
    
    WHY WE SEPARATE .sql AND .py THIS WAY:
      - sql/00_dq_audit.sql : holds the pure SQL logic (syntax-highlighted in VS Code).
      - src/01_dq_audit.py  : orchestrates execution, keeps every result table as a
                              Pandas DataFrame in Spyder's Variable Explorer, and
                              writes a single readable audit report to disk.
"""

#%% Cell 1: Imports, paths & helper setup
# NOTE: Re-running Cell 1 resets `results` and `report_lines` cleanly if you
#       want to re-generate the full text report from scratch without duplicates.

import sys                                         # Used only to ensure src/ is importable
from pathlib import Path                           # Clean cross-platform path handling
import pandas as pd                                # Type annotation & DataFrame display control

# Safety line so `from db_utils import ...` works regardless of whether you run
# this script cell-by-cell in Spyder OR from the repo root via `python src/01_dq_audit.py`.
SRC_DIR = Path(__file__).resolve().parent          # Points to C:\code\case\src
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# Pull shared paths, DB engine, and SQL-block runner from our helper module
from db_utils import OUT_DIR, PROJECT_ROOT, get_engine, mirror_to_onedrive, run_sql_block


# 1. Create the SQLAlchemy connection engine to localhost:5433/avelios_case
engine = get_engine()

# 2. Point to the cell-separated SQL audit file edited in VS Code
SQL_PATH = PROJECT_ROOT / "sql" / "00_dq_audit.sql"

# 3. Create the outputs/ folder automatically if it does not exist yet
#    parents=True  : creates any missing parent folders in the path
#    exist_ok=True : does not raise an error if outputs/ already exists
OUT_DIR.mkdir(parents=True, exist_ok=True)
REPORT_PATH = OUT_DIR / "dq_audit_report.txt"

# 4. In-memory containers populated as each section runs:
#    - `results`      : maps each SQL block name -> its Pandas DataFrame, so you can
#                       double-click `results` in Spyder's Variable Explorer to inspect
#                       any table interactively (e.g., results["obs_all_analytes"]).
#    - `report_lines` : collects formatted text chunks to save as one .txt report in Cell 8.
results: dict[str, pd.DataFrame] = {}
report_lines: list[str] = []


def run_section(title: str, block_names: list[str]) -> None:
    """
    Execute a group of named SQL blocks from 00_dq_audit.sql in order,
    store every returned DataFrame in `results`, print it to the IPython
    console, and append the exact text to `report_lines`.
    """
    # Build a clear visual section divider (78 '=' characters wide)
    header = f"\n{'=' * 78}\n{title}\n{'=' * 78}"
    print(header)
    report_lines.append(header)

    for name in block_names:
        # Execute ONE '-- %% <name>' SQL block in PostgreSQL and get a DataFrame back
        df = run_sql_block(engine, SQL_PATH, name)

        # Save the DataFrame into our global dict for interactive Spyder inspection
        results[name] = df

        # Format the output block:
        # - df.to_string(index=False) prints EVERY column and EVERY row without
        #   Pandas's default '...' truncation and hides the meaningless 0,1,2 row index.
        # - If a check returns 0 rows (e.g., 0 chained merges = good news!), print "(0 rows)".
        body = f"\n--- {name} (rows={len(df)}) ---\n"
        body += df.to_string(index=False) if len(df) > 0 else "(0 rows)"

        print(body)
        report_lines.append(body)


#%% Cell 2: Section 1 — Person Merges, Cross-DB Orphans & Duplicate Identifiers
# Checks:
#   - Does person.is_merged match person_merge? Are there multi-hop merge chains?
#   - Which clinical/observation/finance tables still hold stale pre-merge person_ids?
#   - Are there unmerged duplicate patients sharing KVNR/MRN or Name + Birth Date?
run_section("1. PERSON MERGES, CROSS-DB ORPHANS & IDENTIFIERS", [
    "person_merge_consistency",
    "person_chained_merges",
    "person_cross_db_orphans",
    "person_duplicate_identifiers",
    "person_unmerged_name_dob_dups",
])


#%% Cell 3: Section 2 — Organization Hierarchy & Stay Movements
# Checks:
#   - Counts of clinics, divisions, departments, and wards (+ bed_count completeness)
#   - Wards belonging to >1 department (interdisciplinary fan-out trap)
#   - How many stays transfer across multiple departments (informs BI attribution rule)
run_section("2. ORGANIZATION HIERARCHY & STAY MOVEMENTS", [
    "org_unit_summary",
    "org_multi_parent_wards",
    "stay_movement_counts",
])


#%% Cell 4: Section 3 — Stays, Statuses, Timestamps, Mortality & Right-Censoring
# Checks:
#   - Breakdown of stay_type (inpatient vs outpatient) x status (draft/active/closed/cancelled)
#   - Impossible timestamps (discharge < admission, dates after 01.10.2026 06:00 snapshot)
#   - Sept 2026 discharges (lack full 30-day readmission window -> right-censoring in Part 4)
#   - In-hospital deaths (discharge_reason='079') vs person.is_deceased consistency
run_section("3. STAYS, STATUSES, TIMESTAMPS & CENSORING", [
    "stay_type_status",
    "stay_date_anomalies",
    "stay_mortality_consistency",
    "stay_date_range",
])


#%% Cell 5: Section 4 — Finance Cases, Bridge Gaps, DRGs & Insurers
# Checks:
#   - Billing case statuses (open, coded, billed, cancelled/Storno)
#   - Missing stay <-> finance_case_stay interface links & Fallzusammenführung (FZF) counts
#   - Multi-row drg_grouping history & is_current integrity
#   - DRG weight/LOS sanity & implied Basisfallwert (2025 vs 2026)
#   - Non-unique insurer IK numbers
run_section("4. FINANCE CASES, BRIDGE GAPS, DRG GROUPINGS & INSURERS", [
    "finance_case_status",
    "finance_bridge_coverage",
    "finance_unlinked_stays",
    "finance_drg_multiplicity",
    "finance_drg_sanity",
    "finance_duplicate_insurer_ik",
])


#%% Cell 6: Section 5 — Clinical Diagnoses, Heart Failure (I50) & Surgery Laterality
# Checks:
#   - Diagnosis versioning/revision/deletion flags in clinical_db
#   - Heart Failure (ICD-10-GM I50%) counts in clinical_db vs finance_db (HD vs ND)
#   - Flipped laterality codes between clinical_db.surgery (1=L, 2=R) and
#     finance_db.coded_procedure (1=R, 2=L)
#   - Surgery statuses & schedule vs actual documented timestamps
run_section("5. CLINICAL DIAGNOSES, HEART FAILURE & SURGERY LATERALITY", [
    "clinical_condition_versioning",
    "clinical_hf_i50",
    "finance_hf_i50",
    "clinical_surgery_laterality_swap",
    "clinical_surgery_status",
])


#%% Cell 7: Section 6 — Observation DB: Labs (Analytes, Units, Ceilings) & Vitals
# Checks:
#   - ALL 14 analytes across both labs: duplicate IDs, unit mismatches, '>35000' text ceilings
#   - lab_report statuses & missing/orphan finance_case_id links
#   - lab_result preliminary/withdrawn/superseded flags
#   - Empirical proof of local Berlin (collected_at) vs UTC (received_at) timezone offset
#   - ALL 12 vital-sign parameters: status codes (2=ACTIVE) & min/max range sanity
run_section("6. OBSERVATION DB: LABS & VITALS", [
    "obs_all_analytes",
    "obs_lab_report_linkage",
    "obs_lab_result_flags",
    "obs_lab_timezone_check",
    "obs_all_vitals",
])

#%% Cell 7b: Section 7 — Targeted Drill-Down & Remaining Sanity Sweep

# this is a drill-down, added after the whole file was executed.
    # hence, named 7b.
    # it catchesthe remaining caveats in the dataset, not explored prevously.

# HOW THIS WORKS:
#   - We do NOT write SQL inside Python; instead, run_section() calls
#     db_utils.run_sql_block(), which reads sql/00_dq_audit.sql from disk,
#     extracts each '-- %% <name>' query, executes it in PostgreSQL, and
#     returns the result as a Pandas DataFrame inside `results[name]`.
#   - QUICK TIP: Because Cell 1 initializes `engine` and `run_section`,
#     you can run ONLY Cell 1 + Cell 7b in Spyder right now without waiting
#     for Cells 2-7 to re-run, and save just this drill-down output below.

drilldown_blocks = [
    "dd_lab_outliers",
    "dd_vital_outliers",
    "dd_unlinked_stays_fallback_test",
    "dd_stays_multi_finance_cases",
    "dd_duplicate_kvnr_details",
    "dd_person_demographics_sweep",
    "dd_unchecked_tables_sweep",
]

run_section("7. TARGETED DRILL-DOWN & REMAINING SANITY SWEEP", drilldown_blocks)

# Save a compact standalone text file for ONLY Section 7 so it is easy to review
DRILLDOWN_PATH = OUT_DIR / "dq_drilldown_report.txt"
dd_lines = [
    f"\n--- {name} (rows={len(results[name])}) ---\n"
    + (results[name].to_string(index=False) if len(results[name]) > 0 else "(0 rows)")
    for name in drilldown_blocks
]
DRILLDOWN_PATH.write_text("\n".join(dd_lines), encoding="utf-8")
print(f"\nSaved drill-down report to: {DRILLDOWN_PATH}")

mirror_to_onedrive(DRILLDOWN_PATH)

# Saved drill-down report to: C:\code\case\outputs\dq_drilldown_report.txt

#%% Cell 8: Save full audit report to disk
# Join all collected text blocks with newline separators and write as UTF-8
# (UTF-8 preserves German umlauts like ä, ö, ü, ß in department/lab names).
REPORT_PATH.write_text("\n".join(report_lines), encoding="utf-8")
print(f"\nSaved complete audit report to: {REPORT_PATH}")
print(f"Total checks stored in `results` dict: {len(results)}")

mirror_to_onedrive(REPORT_PATH)

# %% out

    # Saved complete audit report to: C:\code\case\outputs\dq_audit_report.txt
    # Total checks stored in `results` dict: 28
