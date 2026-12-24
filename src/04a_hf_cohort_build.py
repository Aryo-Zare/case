"""
04a_hf_cohort_build.py
----------------------
PHASE 4 (Step 1): Build & Inspect the Heart Failure Research Cohort (Case Part 4)

PURPOSE:
  1) Execute `sql/04_hf_cohort.sql` to materialize `gold.fact_hf_research_cohort`
     inside PostgreSQL (1 row = 1 completed inpatient Heart Failure stay).
  2) Run the 3 cohort diagnostic checks and write `outputs/hf_cohort_inspection.txt`
     so we can finalize inclusion/exclusion cutoffs from real data before modeling.
  3) Pull the table into Pandas, compute clinical derived variables (CKD-EPI 2021
     race-free eGFR, log2(NT-proBNP), ordered NT-proBNP quartiles), attach full
     provenance metadata (`df.attrs`), and save `outputs/hf_analysis_dataset.pkl`
     for fast, reproducible statistical modeling in Spyder.
"""

#%% Cell 1: Imports & database connection
import sys
from pathlib import Path
import numpy as np
import pandas as pd

# Ensure C:\code\case\src is importable whether run cell-by-cell in Spyder or via CLI
SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from db_utils import OUT_DIR, PROJECT_ROOT, get_engine, mirror_to_onedrive, run_sql_block

engine = get_engine()
SQL_HF_PATH = PROJECT_ROOT / "sql" / "04_hf_cohort.sql"
OUT_DIR.mkdir(parents=True, exist_ok=True)



#%% Cell 2: Materialize gold.fact_hf_research_cohort in PostgreSQL
print("Building gold.fact_hf_research_cohort in PostgreSQL ...")
run_sql_block(engine, SQL_HF_PATH, "build_gold_hf_research_cohort")
print("Done: gold.fact_hf_research_cohort created successfully.")


#%% Cell 3: Run the 3 empirical cohort inspection checks & save text report
# Inspecting these numbers BEFORE writing statistical models ensures our cohort
# definition (HD vs HD+ND, lab timing window, readmission denominator) is grounded
# in real sample sizes rather than guesswork.
inspection_blocks = [
    ("1. HF COHORT OVERVIEW (HD vs ND, DEATHS, CENSORING, DQ)", "inspect_hf_cohort_overview"),
    ("2. ADMISSION NT-PROBNP TIMING & LAB COVERAGE",            "inspect_ntprobnp_timing_and_coverage"),
    ("3. 30-DAY READMISSIONS & COMORBIDITY PREVALENCE",         "inspect_readmission_and_comorbidities"),
]

report_lines = []
hf_checks = {}  # Inspect any summary DataFrame directly in Spyder's Variable Explorer

for title, block_name in inspection_blocks:
    df_chk = run_sql_block(engine, SQL_HF_PATH, block_name)
    hf_checks[block_name] = df_chk
    section = f"\n{'=' * 78}\n{title}\n{'=' * 78}\n{df_chk.to_string(index=False)}"
    print(section)
    report_lines.append(section)

INSPECT_PATH = OUT_DIR / "hf_cohort_inspection.txt"
INSPECT_PATH.write_text("\n".join(report_lines), encoding="utf-8")
mirror_to_onedrive(INSPECT_PATH)

print(f"\nSaved cohort inspection report to: {INSPECT_PATH}")


#%% Cell 4: Pull cohort into Pandas, engineer clinical features & save binary .pkl
def compute_ckd_epi_2021_egfr(
    scr_mg_dl: pd.Series,
    age_years: pd.Series,
    sex_label: pd.Series,
) -> pd.Series:
    """
    Compute estimated Glomerular Filtration Rate (eGFR, mL/min/1.73m^2) using the
    official CKD-EPI 2021 race-free creatinine equation (Inker et al., NEJM 2021):

        eGFR = 142 * min(Scr/k, 1)^alpha * max(Scr/k, 1)^(-1.200)
                   * 0.9938^Age * (1.012 if female else 1.0)

      - Female: k = 0.7, alpha = -0.241
      - Male  : k = 0.9, alpha = -0.302

    Clinical rationale (crucial for interview):
      Impaired renal clearance elevates NT-proBNP independently of cardiac wall stress.
      Adjusting for CKD-EPI eGFR (rather than raw creatinine alone) accounts for
      age- and sex-dependent muscle mass differences.
    """
    scr = pd.to_numeric(scr_mg_dl, errors="coerce")
    age = pd.to_numeric(age_years, errors="coerce")
    is_female = sex_label == "female"
    is_male = sex_label == "male"

    # Valid only when creatinine > 0, age > 0, and sex is male or female
    valid = scr.gt(0) & age.gt(0) & (is_female | is_male)

    kappa = np.where(is_female, 0.7, 0.9)
    alpha = np.where(is_female, -0.241, -0.302)
    sex_mult = np.where(is_female, 1.012, 1.0)

    ratio = scr / kappa
    egfr_vals = (
        142.0
        * np.power(np.minimum(ratio, 1.0), alpha)
        * np.power(np.maximum(ratio, 1.0), -1.200)
        * np.power(0.9938, age)
        * sex_mult
    )
    return pd.Series(np.where(valid, np.round(egfr_vals, 1), np.nan), index=scr_mg_dl.index)


# Load full Heart Failure cohort from PostgreSQL
df_hf = pd.read_sql("SELECT * FROM gold.fact_hf_research_cohort", engine)

# 1. Compute CKD-EPI 2021 eGFR (mL/min/1.73m^2) from harmonized mg/dL creatinine
df_hf["adm_egfr_ckd_epi"] = compute_ckd_epi_2021_egfr(
    df_hf["adm_creatinine_mg_dl"],
    df_hf["age_at_admission"],
    df_hf["sex_label"],
)

# 2. Compute log2(NT-proBNP):
#    Why log2 instead of natural log (ln)?
#    A +1 unit increase in log2(NT-proBNP) equals an exact DOUBLING (2x) of NT-proBNP,
#    making regression slopes & Odds Ratios immediately intuitive for cardiologists!
df_hf["log2_adm_ntprobnp"] = np.where(
    df_hf["adm_ntprobnp_pg_ml"].notna() & (df_hf["adm_ntprobnp_pg_ml"] > 0),
    np.log2(df_hf["adm_ntprobnp_pg_ml"]),
    np.nan,
)

# 3. Compute log-transformed LOS (for right-skewed LOS modeling)
df_hf["log_los_days"] = np.where(
    df_hf["los_days_exact"].notna() & (df_hf["los_days_exact"] > 0),
    np.log(df_hf["los_days_exact"]),
    np.nan,
)

# 4. Create an ORDERED Pandas Categorical for NT-proBNP quartiles (Q1 -> Q4)
#    across all HF stays with a measured NT-proBNP. Saving as .pkl preserves this
#    exact Q1 < Q2 < Q3 < Q4 ordering automatically for tables and Matplotlib plots.
quartile_labels = ["Q1 (Lowest)", "Q2", "Q3", "Q4 (Highest)"]
has_bnp = df_hf["adm_ntprobnp_pg_ml"].notna()
df_hf["ntprobnp_quartile_all_hf"] = pd.Categorical(
    [np.nan] * len(df_hf),
    categories=quartile_labels,
    ordered=True,
)
df_hf.loc[has_bnp, "ntprobnp_quartile_all_hf"] = pd.qcut(
    df_hf.loc[has_bnp, "adm_ntprobnp_pg_ml"],
    q=4,
    labels=quartile_labels,
)

# 5. Attach provenance metadata to df_hf.attrs (preserved inside binary .pkl)
df_hf.attrs = {
    "source_table": "gold.fact_hf_research_cohort",
    "grain": "1 row per completed inpatient Heart Failure stay (confirmed I50%)",
    "snapshot_cutoff": "2026-10-01 06:00 Europe/Berlin",
    "readmission_censor_cutoff": "2026-09-01 06:00 Europe/Berlin",
    "egfr_formula": "CKD-EPI 2021 creatinine (race-free)",
}

# 6. Save binary Pickle snapshot for fast Spyder iteration in Phase 4 Step 2 (modeling)
PKL_PATH = OUT_DIR / "hf_analysis_dataset.pkl"
df_hf.to_pickle(PKL_PATH)

print(f"\nSaved {len(df_hf)} Heart Failure stays ({df_hf.shape[1]} columns) to: {PKL_PATH}")
print("\nQuick missingness summary for key modeling variables:")
key_cols = [
    "adm_ntprobnp_pg_ml", "adm_creatinine_mg_dl", "adm_egfr_ckd_epi",
    "adm_sodium_mmol_l", "adm_hemoglobin_g_dl", "adm_crp_mg_l",
    "adm_sbp_mmhg", "adm_hr_bpm", "los_days_exact", "is_readmitted_30d_all_cause",
]
miss_df = pd.DataFrame({
    "non_null": df_hf[key_cols].notna().sum(),
    "missing": df_hf[key_cols].isna().sum(),
    "pct_present": (100.0 * df_hf[key_cols].notna().mean()).round(1),
})
print(miss_df.to_string())

# save
MISS_PKL_PATH = OUT_DIR / "missingness_for_key_modeling_variables.pkl"
miss_df.to_pickle(MISS_PKL_PATH)
mirror_to_onedrive(PKL_PATH)
mirror_to_onedrive(MISS_PKL_PATH)


# %%% out

'''
    Saved 481 Heart Failure stays (70 columns) to: 
        F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\hf_analysis_dataset.pkl
    
    Quick missingness summary for key modeling variables:
                                 non_null  missing  pct_present
    adm_ntprobnp_pg_ml                480        1         99.8
    adm_creatinine_mg_dl              480        1         99.8
    adm_egfr_ckd_epi                  479        2         99.6
    adm_sodium_mmol_l                 480        1         99.8
    adm_hemoglobin_g_dl               480        1         99.8
    adm_crp_mg_l                      480        1         99.8
    adm_sbp_mmhg                      481        0        100.0
    adm_hr_bpm                        481        0        100.0
    los_days_exact                    481        0        100.0
    is_readmitted_30d_all_cause       435       46         90.4
'''

# %% Explore

df_hf.shape
    # Out[13]: (481, 70)

list(df_hf.columns)
'''
    Out[14]: 
    ['stay_id',
     'master_person_id',
     'hf_stay_seq_num',
     'is_index_hf_stay',
     'clinic_name',
     'clinic_short_name',
     'discharge_dept_name',
     'admission_cause',
     'is_emergency_admission',
     'admitted_at_local',
     'discharged_at_local',
     'discharge_month',
     'sex_label',
     'age_at_admission',
     'dq_implausible_age',
     'has_clinical_hf',
     'has_finance_hf',
     'clinical_hf_diag_type',
     'finance_hf_diag_type',
     'hf_diag_type',
     'is_primary_hf_hd',
     'hf_icd_code',
     'nyha_label',
     'is_nyha_iv',
     'n_other_confirmed_icds',
     'comorb_afib',
     'comorb_cad',
     'comorb_hypertension',
     'comorb_diabetes',
     'comorb_ckd',
     'comorb_copd',
     'n_ntprobnp_in_stay',
     'adm_ntprobnp_pg_ml',
     'adm_ntprobnp_is_censored',
     'adm_ntprobnp_censor_op',
     'adm_ntprobnp_lab',
     'adm_ntprobnp_loinc_backfilled',
     'adm_ntprobnp_hours_since_adm',
     'last_ntprobnp_pg_ml',
     'last_ntprobnp_hours_since_adm',
     'adm_creatinine_mg_dl',
     'adm_creatinine_hours',
     'adm_sodium_mmol_l',
     'adm_potassium_mmol_l',
     'adm_hemoglobin_g_dl',
     'adm_crp_mg_l',
     'adm_troponin_ng_l',
     'adm_sbp_mmhg',
     'adm_dbp_mmhg',
     'adm_hr_bpm',
     'adm_spo2_pct',
     'adm_weight_kg',
     'finance_case_id',
     'is_fallzusammenfuehrung',
     'drg_code',
     'effective_weight',
     'los_hours',
     'los_days_exact',
     'los_calendar_days',
     'discharge_reason',
     'is_in_hospital_death',
     'is_right_censored_30d',
     'is_eligible_30d_readmission',
     'days_to_next_inpatient_adm',
     'is_readmitted_30d_all_cause',
     'is_readmitted_30d_hf',
     'adm_egfr_ckd_epi',
     'log2_adm_ntprobnp',
     'log_los_days',
     'ntprobnp_quartile_all_hf']
'''


df_hf.iloc[:4,:2]
    # Out[21]: 
    #                                 stay_id                      master_person_id
    # 0  00a5fb7a-5c16-43ca-9958-24e4d3e3d776  79efd458-e01f-471a-a3a4-44b7766b164a
    # 1  0154785e-df58-4ac9-bff2-45e89937dd6a  2d059321-c7a4-4620-9e61-f10112c471c2
    # 2  0169b9ff-7f03-477e-88d4-f4aa12ae6de9  0c82d7c5-0494-4fda-b98d-edcd3d04d8ad
    # 3  01d7dc1b-6550-45fd-acbb-d9074929f81a  b0045f36-d3b2-488a-a175-bab4aca1ef00
df_hf.iloc[:4,2:4]
    # Out[20]: 
    #    hf_stay_seq_num  is_index_hf_stay
    # 0                1              True
    # 1                1              True
    # 2                1              True
    # 3                1              True

