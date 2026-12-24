"""
    04b_hf_analysis.py
    ------------------
    PHASE 4 (Step 2): Heart Failure & Admission NT-proBNP Statistical Study (Case Part 4)
    
    RESEARCH QUESTION:
      In hospitalized Heart Failure patients (confirmed ICD-10-GM I50.13 / I50.14),
      is elevated admission NT-proBNP independently associated with:
        (A) Longer hospital Length of Stay (LOS), and
        (B) Higher 30-day all-cause inpatient readmission risk
      after adjusting for age, sex, renal clearance (CKD-EPI 2021 eGFR), NYHA severity,
      primary vs. secondary HF diagnosis (HD vs. ND), admission urgency, and hospital?
    
    STRUCTURE (Spyder #%% cells):
      Cell 1 : Imports, paths & auto-detection of hf_analysis_dataset.pkl
      Cell 2 : CONSORT cohort flow & clean analytical flags (0-24h admission window)
      Cell 3 : Table 1 — Baseline characteristics stratified by NT-proBNP quartiles
      Cell 4 : Outcome A — Length of Stay (Spearman, Kruskal-Wallis, Log-LOS OLS)
      Cell 5 : Outcome B — 30-Day Readmission (Wilson CIs, Logit, ROC-AUC, Serial BNP)
      Cell 6 : Sensitivity & Robustness Suite (7 models incl. HD-only & Hafen lab check)
      Cell 7 : Write full statistical report to outputs/hf_statistical_report.txt
      Cell 8 : Export 3 publication-grade Matplotlib vector figures (.svg & .pdf -> OneDrive)
"""

#%% Cell 1: Imports, paths & dataset loader
import sys
from pathlib import Path
import numpy as np
import pandas as pd
from scipy import stats
import statsmodels.api as sm
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

# Ensure C:\code\case\src is importable whether run in Spyder or via terminal
SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from db_utils import FIG_DIR, ONEDRIVE_MIRROR_DIR, OUT_DIR, PROJECT_ROOT, get_engine, mirror_to_onedrive

OUT_DIR.mkdir(parents=True, exist_ok=True)
FIG_DIR.mkdir(parents=True, exist_ok=True)

# Locate the binary Pickle saved in Step 1 (checks repo outputs/ first, then optional OneDrive)
PKL_CANDIDATES = [OUT_DIR / "hf_analysis_dataset.pkl"]
if ONEDRIVE_MIRROR_DIR is not None:
    PKL_CANDIDATES.append(ONEDRIVE_MIRROR_DIR / "hf_analysis_dataset.pkl")

df_raw = None
for pkl_path in PKL_CANDIDATES:
    if pkl_path.exists():
        df_raw = pd.read_pickle(pkl_path)
        print(f"Loaded {len(df_raw)} HF stays from Pickle: {pkl_path}")
        break

if df_raw is None:
    raise FileNotFoundError(
        "Could not locate hf_analysis_dataset.pkl in OneDrive or outputs/. "
        "Please run src/04a_hf_cohort_build.py first."
    )

# Global accumulator for the formatted text report written in Cell 7
report_sections: list[str] = []


def add_section(title: str, body: str) -> None:
    """Print a clearly delimited section to IPython console and queue it for the .txt report."""
    block = f"\n{'=' * 82}\n{title}\n{'=' * 82}\n{body}"
    print(block)
    report_sections.append(block)


#%% Cell 2: CONSORT Cohort Flow & Feature Scaling for Regression
# ---------------------------------------------------------------------
# EPIDEMIOLOGICAL COHORT DEFINITION (backed by hf_cohort_inspection.txt):
#   Start : All completed inpatient stays with confirmed I50% (n = 481)
#   Excl 1: Missing NT-proBNP lab (n = 1 HD stay)
#   Excl 2: Earliest NT-proBNP collected outside [0, 24h] of admission
#           (n = 1 ND stay at -704.8h, i.e., 29.4 days pre-admission bleed-over)
#   -> Primary Analysis Cohort (Outcome A — LOS) : n = 479 stays
#      * All 479 had NT-proBNP drawn within 0.3–1.2 hours of admission!
#      * Retains all 102 MVZ Labor Hafen stays & all 4 '>35,000' ceiling values.
#   -> Readmission Subcohort (Outcome B — 30-day all-cause readmission):
#      Excl 3: In-hospital deaths (discharge_reason='079', competing risk)
#      Excl 4: Discharged >= 2026-09-01 06:00 (right-censored, <30d follow-up)
# ---------------------------------------------------------------------
df = df_raw.copy()

# Boolean inclusion masks for transparent CONSORT step counts
has_bnp = df["adm_ntprobnp_pg_ml"].notna()
within_24h = (
    has_bnp
    & df["adm_ntprobnp_hours_since_adm"].ge(0)
    & df["adm_ntprobnp_hours_since_adm"].le(24)
)

n_total = len(df)
n_missing_bnp = int((~has_bnp).sum())
n_outside_24h = int((has_bnp & ~within_24h).sum())

# Primary analytical cohort: true admission NT-proBNP (0-24h)
df_ana = df[within_24h].copy().reset_index(drop=True)

# Recompute balanced NT-proBNP quartiles (Q1-Q4) strictly on the final analysis cohort
QUARTILE_LABELS = ["Q1 (Lowest)", "Q2", "Q3", "Q4 (Highest)"]
df_ana["bnp_quartile"], bnp_edges = pd.qcut(
    df_ana["adm_ntprobnp_pg_ml"],
    q=4,
    labels=QUARTILE_LABELS,
    retbins=True,
)
df_ana["bnp_quartile"] = pd.Categorical(
    df_ana["bnp_quartile"], categories=QUARTILE_LABELS, ordered=True
)

# Clinically interpretable regressor scaling (makes regression betas easy to present):
#   - log2_adm_ntprobnp : +1 unit = exact DOUBLING (2x) of admission NT-proBNP
#   - age_10yr          : +1 unit = +10 years of age
#   - egfr_10unit       : +1 unit = +10 mL/min/1.73m^2 better renal clearance
#   - Binary indicators : explicitly cast to float/int (0/1) for statsmodels safety
df_ana["age_10yr"] = df_ana["age_at_admission"].astype(float) / 10.0
df_ana["egfr_10unit"] = df_ana["adm_egfr_ckd_epi"].astype(float) / 10.0
df_ana["is_female"] = np.where(
    df_ana["sex_label"] == "female", 1.0,
    np.where(df_ana["sex_label"] == "male", 0.0, np.nan),
)
df_ana["is_nyha_iv_num"] = df_ana["is_nyha_iv"].astype(int).astype(float)
df_ana["is_hd_num"] = df_ana["is_primary_hf_hd"].astype(int).astype(float)
df_ana["is_emerg_num"] = df_ana["is_emergency_admission"].astype(int).astype(float)
df_ana["is_hafen_lab"] = (df_ana["adm_ntprobnp_lab"] == "MVZ Labor Hafen").astype(float)

# Serial NT-proBNP trajectory (for the 99% of stays with >=2 measurements during hospitalization)
# Negative % change = successful decongestion (NT-proBNP fell during the stay)
has_serial = (df_ana["n_ntprobnp_in_stay"] >= 2) & df_ana["last_ntprobnp_pg_ml"].notna()
df_ana["ntprobnp_pct_change"] = np.where(
    has_serial,
    100.0 * (df_ana["last_ntprobnp_pg_ml"] - df_ana["adm_ntprobnp_pg_ml"]) / df_ana["adm_ntprobnp_pg_ml"],
    np.nan,
)
df_ana["log2_last_ntprobnp"] = np.where(
    df_ana["last_ntprobnp_pg_ml"].notna() & (df_ana["last_ntprobnp_pg_ml"] > 0),
    np.log2(df_ana["last_ntprobnp_pg_ml"]),
    np.nan,
)

# Readmission analysis subcohort (excludes in-hospital deaths & Sept 2026 right-censored stays)
n_deaths_in_ana = int(df_ana["is_in_hospital_death"].sum())
n_censored_in_ana = int((df_ana["is_right_censored_30d"] & ~df_ana["is_in_hospital_death"]).sum())
# readm : readmission.
df_readm = df_ana[df_ana["is_eligible_30d_readmission"]].copy().reset_index(drop=True)
# Explicit float 0.0/1.0 outcome (original column is object dtype due to SQL NULLs)
df_readm["readm_30d_y"] = df_readm["is_readmitted_30d_all_cause"].astype(bool).astype(float)
df_readm["readm_30d_hf_y"] = df_readm["is_readmitted_30d_hf"].astype(bool).astype(float)

consort_text = "\n".join([
    f"All completed inpatient HF stays (confirmed I50%)         : {n_total:>4d} (unique patients: {df['master_person_id'].nunique()})",
    f"  (-) Excluded: missing NT-proBNP                         : {n_missing_bnp:>4d}",
    f"  (-) Excluded: earliest NT-proBNP outside 0-24h (-704.8h): {n_outside_24h:>4d}",
    f"=> PRIMARY ANALYSIS COHORT (Outcome A — LOS)              : {len(df_ana):>4d} (unique patients: {df_ana['master_person_id'].nunique()})",
    f"   - HD (primary HF) / ND (secondary HF)                  : {int(df_ana['is_primary_hf_hd'].sum())} / {int((~df_ana['is_primary_hf_hd']).sum())}",
    f"   - From MVZ Labor Hafen (rescued by Phase 2 LOINC fix)  : {int(df_ana['is_hafen_lab'].sum())} ({100*df_ana['is_hafen_lab'].mean():.1f}%)",
    f"   - Assay ceiling '>35,000 pg/mL' preserved in Q4        : {int(df_ana['adm_ntprobnp_is_censored'].sum())}",
    f"   - Implausible age (>110 yrs, tested in sensitivity)    : {int(df_ana['dq_implausible_age'].sum())}",
    f"   - NT-proBNP quartile boundaries (pg/mL)                : "
    + " | ".join(f"{bnp_edges[i]:,.0f}–{bnp_edges[i+1]:,.0f}" for i in range(4)),
    f"  (-) Excluded for 30d Readmission: in-hospital deaths    : {n_deaths_in_ana:>4d} (competing risk)",
    f"  (-) Excluded for 30d Readmission: Sept 2026 discharges  : {n_censored_in_ana:>4d} (right-censored <30d)",
    f"=> READMISSION COHORT (Outcome B — 30-Day Readmission)    : {len(df_readm):>4d} (unique patients: {df_readm['master_person_id'].nunique()})",
    f"   - 30-day all-cause readmissions                        : {int(df_readm['readm_30d_y'].sum())} ({100*df_readm['readm_30d_y'].mean():.1f}%)",
    f"   - 30-day HF-specific readmissions                      : {int(df_readm['readm_30d_hf_y'].sum())} ({100*df_readm['readm_30d_hf_y'].mean():.1f}%)",
])
add_section("1. CONSORT COHORT FLOW & EXCLUSION AUDIT", consort_text)


#%% Cell 3: Table 1 — Baseline Characteristics Stratified by NT-proBNP Quartiles
def fmt_p(p: float) -> str:
    """Format p-values cleanly for clinical publication tables."""
    if pd.isna(p):
        return "NA"
    if p < 0.001:
        return "<0.001"
    return f"{p:.3f}"


def build_table1(data: pd.DataFrame, group_col: str = "bnp_quartile") -> pd.DataFrame:
    """
    Generate a standard medical manuscript Table 1 comparing demographics, severity,
    comorbidities, admission labs/vitals, and outcomes across NT-proBNP quartiles.
      - Continuous (skewed)    : Median [IQR] + Kruskal-Wallis H-test p-value
      - Continuous (symmetric) : Mean ± SD    + Kruskal-Wallis H-test p-value (robust)
      - Categorical (binary)   : n (%)        + Pearson Chi-Square p-value
    """
    groups = list(data[group_col].cat.categories)
    rows = []

    # Row 0: Sample size per quartile
    n_row = {"Variable": "Stays, n", "Overall": str(len(data))}
    for g in groups:
        n_row[g] = str(int((data[group_col] == g).sum()))
    n_row["p-value"] = ""
    rows.append(n_row)

    # Helper for continuous variables
    def add_cont(col: str, label: str, style: str = "median_iqr", digits: int = 1) -> None:
        rec = {"Variable": label}
        for tag, sub in [("Overall", data)] + [(g, data[data[group_col] == g]) for g in groups]:
            s = sub[col].dropna()
            if len(s) == 0:
                rec[tag] = "NA"
            elif style == "mean_sd":
                rec[tag] = f"{s.mean():.{digits}f} ± {s.std():.{digits}f}"
            else:
                q25, q50, q75 = s.quantile([0.25, 0.50, 0.75])
                rec[tag] = f"{q50:,.{digits}f} [{q25:,.{digits}f}–{q75:,.{digits}f}]"
        # Non-parametric Kruskal-Wallis test across the 4 quartiles
        samples = [data.loc[data[group_col] == g, col].dropna().values for g in groups]
        samples = [arr for arr in samples if len(arr) > 0]
        _, pval = stats.kruskal(*samples) if len(samples) >= 2 else (np.nan, np.nan)
        rec["p-value"] = fmt_p(pval)
        rows.append(rec)

    # Helper for binary (True/False or 1/0) variables
    def add_bin(col: str, label: str) -> None:
        rec = {"Variable": label}
        valid_df = data[data[col].notna()].copy()
        valid_df["_b"] = valid_df[col].astype(bool).astype(int)
        for tag, sub in [("Overall", valid_df)] + [(g, valid_df[valid_df[group_col] == g]) for g in groups]:
            n_pos = int(sub["_b"].sum())
            denom = len(sub)
            rec[tag] = f"{n_pos} ({100.0 * n_pos / denom:.1f}%)" if denom > 0 else "NA"
        ct = pd.crosstab(valid_df[group_col], valid_df["_b"])
        _, pval, _, _ = stats.chi2_contingency(ct) if ct.shape[1] == 2 else (np.nan, np.nan, None, None)
        rec["p-value"] = fmt_p(pval)
        rows.append(rec)

    # Demographics & Clinical Presentation
    add_cont("adm_ntprobnp_pg_ml", "Admission NT-proBNP (pg/mL), med [IQR]", "median_iqr", 0)
    add_cont("age_at_admission", "Age (years), mean ± SD", "mean_sd", 1)
    add_bin("is_female", "Female sex, n (%)")
    add_bin("is_primary_hf_hd", "Primary HF diagnosis (HD), n (%)")
    add_bin("is_nyha_iv", "NYHA Class IV (I50.14), n (%)")
    add_bin("is_emergency_admission", "Emergency admission, n (%)")
    add_bin("is_hafen_lab", "MVZ Labor Hafen (rescued LOINC), n (%)")

    # Comorbidities
    add_bin("comorb_afib", "Atrial fibrillation (I48), n (%)")
    add_bin("comorb_hypertension", "Hypertension (I10-I15), n (%)")
    add_bin("comorb_diabetes", "Diabetes mellitus (E10-E14), n (%)")
    add_bin("comorb_ckd", "Chronic kidney disease (N18), n (%)")

    # Admission Labs & Vitals
    add_cont("adm_creatinine_mg_dl", "Admission Creatinine (mg/dL), med [IQR]", "median_iqr", 2)
    add_cont("adm_egfr_ckd_epi", "Admission eGFR (CKD-EPI), mean ± SD", "mean_sd", 1)
    add_cont("adm_sodium_mmol_l", "Admission Sodium (mmol/L), mean ± SD", "mean_sd", 1)
    add_cont("adm_hemoglobin_g_dl", "Admission Hemoglobin (g/dL), mean ± SD", "mean_sd", 1)
    add_cont("adm_crp_mg_l", "Admission CRP (mg/L), med [IQR]", "median_iqr", 1)
    add_cont("adm_sbp_mmhg", "Admission Systolic BP (mmHg), mean ± SD", "mean_sd", 1)
    add_cont("adm_hr_bpm", "Admission Heart Rate (/min), mean ± SD", "mean_sd", 1)

    # Outcomes & Serial Biomarker
    add_cont("ntprobnp_pct_change", "In-hospital NT-proBNP change (%), med [IQR]", "median_iqr", 1)
    add_cont("los_days_exact", "Length of Stay (days), med [IQR]", "median_iqr", 2)
    add_bin("is_in_hospital_death", "In-hospital mortality (079), n (%)")
    add_bin("is_readmitted_30d_all_cause", "30-day all-cause readmission (eligible), n (%)")
    add_bin("is_readmitted_30d_hf", "30-day HF readmission (eligible), n (%)")

    return pd.DataFrame(rows)


df_table1 = build_table1(df_ana)
add_section("2. TABLE 1: BASELINE CHARACTERISTICS & OUTCOMES BY NT-PROBNP QUARTILE", df_table1.to_string(index=False))


#%% Cell 4: Outcome A — Length of Stay (Unadjusted + Multivariable Log-LOS OLS)
# ---------------------------------------------------------------------
# STATISTICAL RATIONALE FOR LOS:
#   - Hospital LOS is strictly positive and right-skewed.
#   - Modeling `log(los_days_exact)` via OLS gives a clean multiplicative interpretation:
#       % change in LOS per unit predictor = (exp(beta) - 1) * 100
#     For `log2_adm_ntprobnp`, this directly yields the "% change in LOS per DOUBLING
#     of admission NT-proBNP" — adjusted for confounders!
#   - Because some patients have >1 HF stay (479 stays across ~435 unique patients),
#     standard errors are CLUSTERED by `master_person_id` to prevent artificially
#     narrow confidence intervals from within-patient correlation.
# ---------------------------------------------------------------------
def fit_los_ols(
    data: pd.DataFrame,
    predictors: list[str],
    include_hospital_fe: bool = True,
) -> tuple[sm.regression.linear_model.RegressionResultsWrapper, pd.DataFrame]:
    """
    Fit multivariable log-LOS OLS with patient-clustered standard errors.
    Returns (fitted_model, tidy_summary_dataframe).
    """
    needed = ["log_los_days", "master_person_id"] + predictors
    if include_hospital_fe:
        needed.append("clinic_short_name")

    sub = data[needed].dropna().copy()
    X = sub[predictors].astype(float).copy()

    # Add hospital fixed effects (reference = KNM, largest hospital) to absorb site differences
    if include_hospital_fe:
        hosp_dummies = pd.get_dummies(sub["clinic_short_name"], prefix="hosp", dtype=float)
        ref_col = "hosp_KNM"
        if ref_col in hosp_dummies.columns:
            hosp_dummies = hosp_dummies.drop(columns=[ref_col])
        else:
            hosp_dummies = hosp_dummies.iloc[:, 1:]
        # Drop any zero-variance dummy (e.g., in smaller subgroup sensitivity checks)
        hosp_dummies = hosp_dummies.loc[:, hosp_dummies.nunique() > 1]
        X = pd.concat([X, hosp_dummies], axis=1)

    X = sm.add_constant(X, has_constant="add")
    y = sub["log_los_days"].astype(float)

    # Encode UUID master_person_id into integer cluster codes (prevents statsmodels UUID errors)
    cluster_ids = pd.factorize(sub["master_person_id"])[0]
    model = sm.OLS(y, X).fit(cov_type="cluster", cov_kwds={"groups": cluster_ids})

    # Convert log-scale coefficients to intuitive "% change in LOS" with 95% CIs
    ci = model.conf_int()
    tidy = pd.DataFrame({
        "term": model.params.index,
        "beta_log": model.params.values,
        "se_clustered": model.bse.values,
        "pct_change_los": (np.exp(model.params.values) - 1.0) * 100.0,
        "ci_low_pct": (np.exp(ci[0].values) - 1.0) * 100.0,
        "ci_high_pct": (np.exp(ci[1].values) - 1.0) * 100.0,
        "p_value": model.pvalues.values,
    })
    return model, tidy


# Unadjusted non-parametric tests (completely robust to the 4 '>35,000' ceiling values!)
rho_los, p_rho_los = stats.spearmanr(df_ana["adm_ntprobnp_pg_ml"], df_ana["los_days_exact"])
kw_los_stat, kw_los_p = stats.kruskal(
    *[df_ana.loc[df_ana["bnp_quartile"] == q, "los_days_exact"].dropna().values for q in QUARTILE_LABELS]
)

LOS_PREDICTORS = [
    "log2_adm_ntprobnp",
    "age_10yr",
    "is_female",
    "egfr_10unit",
    "is_nyha_iv_num",
    "is_hd_num",
    "is_emerg_num",
]
los_model, df_los_coef = fit_los_ols(df_ana, LOS_PREDICTORS, include_hospital_fe=True)

los_summary_lines = [
    f"Unadjusted Spearman correlation (NT-proBNP vs LOS) : rho = {rho_los:.3f}, p = {fmt_p(p_rho_los)} (n={len(df_ana)})",
    f"Unadjusted Kruskal-Wallis across Q1-Q4 quartiles   : H = {kw_los_stat:.2f}, p = {fmt_p(kw_los_p)}",
    f"Multivariable Log-LOS OLS (patient-clustered SEs)  : n = {int(los_model.nobs)}, R^2 = {los_model.rsquared:.3f}, Adj R^2 = {los_model.rsquared_adj:.3f}",
    "  (Hospital fixed effects included; reference hospital = KNM)",
    "",
    df_los_coef.round({"beta_log": 4, "se_clustered": 4, "pct_change_los": 2, "ci_low_pct": 2, "ci_high_pct": 2, "p_value": 4}).to_string(index=False),
]
add_section("3. OUTCOME A: LENGTH OF STAY (UNADJUSTED & MULTIVARIABLE LOG-LOS OLS)", "\n".join(los_summary_lines))


#%% Cell 5: Outcome B — 30-Day Readmission (Wilson CIs, Logit, ROC-AUC & Serial BNP)
# ---------------------------------------------------------------------
# STATISTICAL RATIONALE FOR 30-DAY READMISSION:
#   - Denominator = 433 eligible stays (excludes 15 in-hospital deaths + 31 Sept 2026
#     right-censored discharges), yielding ~42 all-cause readmission events.
#   - Parsimonious multivariable model (5 core clinical predictors -> ~8.4 events per
#     variable, guarding against overfitting):
#       log2_adm_ntprobnp + age_10yr + egfr_10unit + is_nyha_iv_num + is_hd_num
#   - Standard errors clustered by `master_person_id`.
#   - Exact ROC-AUC computed via Mann-Whitney rank equivalence (zero sklearn dependency).
# ---------------------------------------------------------------------
def wilson_ci(k: int, n: int, z: float = 1.959964) -> tuple[float, float, float]:
    """Return (proportion, lower_95, upper_95) using the Wilson score interval (exact for small rates)."""
    if n == 0:
        return (np.nan, np.nan, np.nan)
    p = k / n
    denom = 1.0 + z**2 / n
    center = (p + z**2 / (2.0 * n)) / denom
    half = (z * np.sqrt((p * (1.0 - p) + z**2 / (4.0 * n)) / n)) / denom
    return (p, max(0.0, center - half), min(1.0, center + half))


def compute_roc_auc(y_true: np.ndarray, y_score: np.ndarray) -> float:
    """Exact ROC-AUC via Mann-Whitney U statistic (identical to sklearn.metrics.roc_auc_score)."""
    y_t = np.asarray(y_true, dtype=int)
    y_s = np.asarray(y_score, dtype=float)
    pos = y_s[y_t == 1]
    neg = y_s[y_t == 0]
    if len(pos) == 0 or len(neg) == 0:
        return np.nan
    u_stat, _ = stats.mannwhitneyu(pos, neg, alternative="two-sided")
    return float(u_stat / (len(pos) * len(neg)))


def fit_readm_logit(
    data: pd.DataFrame,
    predictors: list[str],
    outcome_col: str = "readm_30d_y",
) -> tuple[sm.discrete.discrete_model.BinaryResultsWrapper, pd.DataFrame, float]:
    """
    Fit multivariable Logistic Regression with patient-clustered standard errors.
    Returns (fitted_model, tidy_OR_dataframe, model_roc_auc).
    """
    sub = data[[outcome_col, "master_person_id"] + predictors].dropna().copy()
    X = sm.add_constant(sub[predictors].astype(float), has_constant="add")
    y = sub[outcome_col].astype(float)
    cluster_ids = pd.factorize(sub["master_person_id"])[0]

    # Fit with patient-clustered SEs (fallback to BFGS only if Newton hits flat step in tiny subgroups)
    try:
        model = sm.Logit(y, X).fit(disp=False, cov_type="cluster", cov_kwds={"groups": cluster_ids})
    except Exception:
        model = sm.Logit(y, X).fit(method="bfgs", disp=False, cov_type="cluster", cov_kwds={"groups": cluster_ids})

    ci = model.conf_int()
    tidy = pd.DataFrame({
        "term": model.params.index,
        "beta_logit": model.params.values,
        "se_clustered": model.bse.values,
        "odds_ratio": np.exp(model.params.values),
        "ci_low_or": np.exp(ci[0].values),
        "ci_high_or": np.exp(ci[1].values),
        "p_value": model.pvalues.values,
    })
    auc = compute_roc_auc(y.values, model.predict(X).values)
    return model, tidy, auc


# 1. Unadjusted 30-day readmission rates across NT-proBNP quartiles (with 95% Wilson CIs)
q_readm_rows = []
for q in QUARTILE_LABELS:
    sub_q = df_readm[df_readm["bnp_quartile"] == q]
    k = int(sub_q["readm_30d_y"].sum())
    n = len(sub_q)
    rate, lo, hi = wilson_ci(k, n)
    q_readm_rows.append({
        "bnp_quartile": q,
        "n_eligible": n,
        "n_readmitted": k,
        "rate_pct": round(100.0 * rate, 1),
        "ci_low_pct": round(100.0 * lo, 1),
        "ci_high_pct": round(100.0 * hi, 1),
    })
df_readm_by_q = pd.DataFrame(q_readm_rows)

# Unadjusted statistical tests (Chi-square across quartiles + Mann-Whitney U continuous)
ct_readm = pd.crosstab(df_readm["bnp_quartile"], df_readm["readm_30d_y"])
chi2_readm, p_chi2_readm, _, _ = stats.chi2_contingency(ct_readm)
_, p_mwu_adm_bnp = stats.mannwhitneyu(
    df_readm.loc[df_readm["readm_30d_y"] == 1, "adm_ntprobnp_pg_ml"],
    df_readm.loc[df_readm["readm_30d_y"] == 0, "adm_ntprobnp_pg_ml"],
)
auc_adm_bnp_unadj = compute_roc_auc(df_readm["readm_30d_y"], df_readm["adm_ntprobnp_pg_ml"])

# 2. Multivariable Logistic Regression (parsimonious 5-predictor model)
READM_PREDICTORS = [
    "log2_adm_ntprobnp",
    "age_10yr",
    "egfr_10unit",
    "is_nyha_iv_num",
    "is_hd_num",
]
readm_model, df_readm_coef, auc_readm_mv = fit_readm_logit(df_readm, READM_PREDICTORS)

# 3. Bonus Clinical Insight: Serial NT-proBNP trajectory (Admission -> Last in-hospital value)
sub_serial = df_readm[df_readm["ntprobnp_pct_change"].notna()].copy()
chg_yes = sub_serial.loc[sub_serial["readm_30d_y"] == 1, "ntprobnp_pct_change"]
chg_no = sub_serial.loc[sub_serial["readm_30d_y"] == 0, "ntprobnp_pct_change"]
_, p_mwu_chg = stats.mannwhitneyu(chg_yes, chg_no)
auc_last_bnp = compute_roc_auc(sub_serial["readm_30d_y"], sub_serial["last_ntprobnp_pg_ml"])
auc_pct_chg = compute_roc_auc(sub_serial["readm_30d_y"], sub_serial["ntprobnp_pct_change"])

readm_summary_lines = [
    "Unadjusted 30-Day All-Cause Readmission by Admission NT-proBNP Quartile:",
    df_readm_by_q.to_string(index=False),
    "",
    f"Chi-square across Q1-Q4 quartiles                  : chi2 = {chi2_readm:.2f}, p = {fmt_p(p_chi2_readm)}",
    f"Mann-Whitney U (admission NT-proBNP, readm vs no)  : p = {fmt_p(p_mwu_adm_bnp)}, Unadjusted ROC-AUC = {auc_adm_bnp_unadj:.3f}",
    f"Multivariable Logit (patient-clustered SEs)        : n = {int(readm_model.nobs)}, events = {int(df_readm.loc[readm_model.model.data.row_labels, 'readm_30d_y'].sum())}, ROC-AUC = {auc_readm_mv:.3f}",
    "",
    df_readm_coef.round({"beta_logit": 4, "se_clustered": 4, "odds_ratio": 3, "ci_low_or": 3, "ci_high_or": 3, "p_value": 4}).to_string(index=False),
    "",
    "BONUS CLINICAL INSIGHT — Serial In-Hospital NT-proBNP Trajectory (n=" + str(len(sub_serial)) + " eligible stays with >=2 labs):",
    f"  - Median % change (Adm -> Last), NOT readmitted (n={len(chg_no)}): {chg_no.median():+.1f}% [IQR {chg_no.quantile(0.25):+.1f}% to {chg_no.quantile(0.75):+.1f}%]",
    f"  - Median % change (Adm -> Last), READMITTED     (n={len(chg_yes)}): {chg_yes.median():+.1f}% [IQR {chg_yes.quantile(0.25):+.1f}% to {chg_yes.quantile(0.75):+.1f}%]",
    f"  - Mann-Whitney p-value (% change)                : p = {fmt_p(p_mwu_chg)}",
    f"  - Discrimination comparison (Unadjusted ROC-AUC) : Admission BNP = {auc_adm_bnp_unadj:.3f} | Last BNP = {auc_last_bnp:.3f} | % Change = {auc_pct_chg:.3f}",
]
add_section("4. OUTCOME B: 30-DAY READMISSION & SERIAL NT-PROBNP TRAJECTORY", "\n".join(readm_summary_lines))


#%% Cell 6: Sensitivity & Robustness Suite (7 Controlled Specifications)
# Proves whether our main findings hold under strict epidemiological and DQ perturbations:
#   1) Primary model (baseline reference)
#   2) Primary HF diagnosis ONLY (HD only — pure acute decompensated HF)
#   3) LOS excluding in-hospital deaths (checks whether early death shortens LOS)
#   4) Excluding the 4 stays with dq_implausible_age > 110
#   5) Excluding the 4 stays with censored '>35,000 pg/mL' assay ceiling
#   6) Index (first) HF stay per patient only (completely eliminates repeated measures)
#   7) Data Quality impact test: what if we had NOT rescued MVZ Labor Hafen (dropped 102 stays)?
sens_specs = [
    ("1. Primary cohort (HD+ND, 0-24h)",       df_ana,                                          df_readm,                                          True),
    ("2. Primary HF only (HD only)",           df_ana[df_ana["is_primary_hf_hd"]],              df_readm[df_readm["is_primary_hf_hd"]],            False),
    ("3. Exclude in-hospital deaths (LOS)",    df_ana[~df_ana["is_in_hospital_death"]],         df_readm,                                          True),
    ("4. Exclude implausible age (>110)",      df_ana[~df_ana["dq_implausible_age"]],           df_readm[~df_readm["dq_implausible_age"]],         True),
    ("5. Exclude '>35,000' assay ceiling",     df_ana[~df_ana["adm_ntprobnp_is_censored"]],     df_readm[~df_readm["adm_ntprobnp_is_censored"]],   True),
    ("6. Index (1st) HF stay per patient",     df_ana[df_ana["is_index_hf_stay"]],              df_readm[df_readm["is_index_hf_stay"]],            True),
    # Compare explicitly against 0 (since `is_hafen_lab` is float 0.0/1.0, `~` cannot invert floats)
    ("7. Unharmonized (drop Hafen lab)",       df_ana[df_ana["is_hafen_lab"] == 0],             df_readm[df_readm["is_hafen_lab"] == 0],           True),
]

sens_rows = []
for label, sub_los, sub_rdm, keep_hd_term in sens_specs:
    los_preds = [p for p in LOS_PREDICTORS if keep_hd_term or p != "is_hd_num"]
    rdm_preds = [p for p in READM_PREDICTORS if keep_hd_term or p != "is_hd_num"]

    m_los, t_los = fit_los_ols(sub_los, los_preds, include_hospital_fe=True)
    r_los = t_los.loc[t_los["term"] == "log2_adm_ntprobnp"].iloc[0]

    m_rdm, t_rdm, auc_r = fit_readm_logit(sub_rdm, rdm_preds)
    r_rdm = t_rdm.loc[t_rdm["term"] == "log2_adm_ntprobnp"].iloc[0]
    n_ev = int(sub_rdm.loc[m_rdm.model.data.row_labels, "readm_30d_y"].sum())

    sens_rows.append({
        "specification": label,
        "los_n": int(m_los.nobs),
        "los_pct_per_2x": f"{r_los['pct_change_los']:+.1f}% [{r_los['ci_low_pct']:+.1f}, {r_los['ci_high_pct']:+.1f}]",
        "los_p": fmt_p(r_los["p_value"]),
        "readm_ev_n": f"{n_ev}/{int(m_rdm.nobs)}",
        "readm_or_per_2x": f"{r_rdm['odds_ratio']:.2f} [{r_rdm['ci_low_or']:.2f}, {r_rdm['ci_high_or']:.2f}]",
        "readm_p": fmt_p(r_rdm["p_value"]),
        "readm_auc": round(auc_r, 3),
    })

df_sensitivity = pd.DataFrame(sens_rows)
add_section("5. SENSITIVITY & ROBUSTNESS ANALYSES (EFFECT PER DOUBLING OF NT-PROBNP)", df_sensitivity.to_string(index=False))


#%% Cell 7: Save Full Statistical Report to Disk
REPORT_PATH = OUT_DIR / "hf_statistical_report.txt"
REPORT_PATH.write_text("\n".join(report_sections), encoding="utf-8")
print(f"\nSaved full Heart Failure statistical report to: {REPORT_PATH}")

mirror_to_onedrive(REPORT_PATH)


#%% Cell 8: Export 4 Polished Publication-Grade Matplotlib Vector Figures (.svg & .pdf -> OneDrive)
# Pure native Matplotlib vector rendering (zero Kaleido/Chrome subprocesses).
from matplotlib.ticker import FixedLocator, NullFormatter, NullLocator

plt.rcParams["svg.fonttype"] = "none"   # Keep editable text fonts inside .svg
plt.rcParams["pdf.fonttype"] = 42       # Embed TrueType fonts inside .pdf
plt.rcParams["font.sans-serif"] = ["DejaVu Sans", "Arial", "Segoe UI"]

NAVY = "#1B4F72"
TEAL = "#117A65"
AMBER = "#D68910"
RED = "#B03A2E"
SLATE = "#5D6D7E"
Q_COLORS = ["#5DADE2", "#2E86C1", "#1B4F72", "#922B21"]

# Clean x-axis quartile tick labels reused across Figures 1 & 2
q_tick_labels = [
    f"{QUARTILE_LABELS[i]}\n({bnp_edges[i]:,.0f}–{bnp_edges[i+1]:,.0f})"
    for i in range(4)
]


def fmt_p_label(p: float) -> str:
    """Format a complete p-value string cleanly ('p < 0.001' or 'p = 0.009', never 'p = <0.001')."""
    if pd.isna(p):
        return "p = NA"
    if p < 0.001:
        return "p < 0.001"
    return f"p = {p:.3f}"


def compute_roc_curve(y_true: np.ndarray, y_score: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """
    Compute exact empirical ROC coordinates (fpr, tpr, thresholds, auc) in pure NumPy
    with zero scikit-learn dependency, handling tied scores properly.
    """
    y_t = np.asarray(y_true, dtype=int)
    y_s = np.asarray(y_score, dtype=float)
    valid = ~np.isnan(y_s)
    y_t, y_s = y_t[valid], y_s[valid]

    # Sort descending by predicted risk / biomarker value
    order = np.argsort(-y_s, kind="mergesort")
    y_t, y_s = y_t[order], y_s[order]

    # Evaluate cumulative TP/FP only at the last index of each distinct score value
    distinct_idx = np.where(np.diff(y_s))[0]
    thresh_idx = np.r_[distinct_idx, y_t.size - 1]
    tps = np.cumsum(y_t)[thresh_idx]
    fps = (1 + thresh_idx) - tps

    # Prepend origin (0, 0) for a complete curve from (0,0) to (1,1)
    tps = np.r_[0, tps]
    fps = np.r_[0, fps]
    thresholds = np.r_[np.inf, y_s[thresh_idx]]

    tpr = tps / tps[-1]
    fpr = fps / fps[-1]
    # Compatible with both NumPy 2.x (trapezoid) and NumPy 1.x (trapz)
    auc = float(np.trapezoid(tpr, fpr)) if hasattr(np, "trapezoid") else float(np.trapz(tpr, fpr))
    return fpr, tpr, thresholds, auc


# ----------------------------------------------------------------------
#---- FIGURE 1: Length of Stay by Admission NT-proBNP (Aligned Y-Scale + Header Medians)
# ----------------------------------------------------------------------
Y_CAP_LOS = 50.0   # Prevents 1-2 extreme stays (>50d) from squashing all 4 boxes
Y_LIM_LOS = 58.5   # Extra headroom for the aligned median badge row at top

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.8, 5.6), dpi=150)
fig.suptitle(
    f"Length of Stay Increases Strongly with Admission NT-proBNP (n = {len(df_ana)} HF Stays)",
    fontsize=13, fontweight="bold", y=0.98,
)

# Panel A: Boxplot + jittered individual observations per quartile
rng = np.random.default_rng(42)  # Fixed seed for reproducible horizontal jitter
box_data = [df_ana.loc[df_ana["bnp_quartile"] == q, "los_days_exact"].values for q in QUARTILE_LABELS]
bp = ax1.boxplot(
    box_data,
    positions=np.arange(1, 5),
    widths=0.46,
    patch_artist=True,
    showfliers=False,
    medianprops=dict(color="white", linewidth=2.2),
    whiskerprops=dict(color="#444444", linewidth=1.1),
    capprops=dict(color="#444444", linewidth=1.1),
    zorder=3,
)
for patch, col in zip(bp["boxes"], Q_COLORS):
    patch.set_facecolor(col)
    patch.set_alpha(0.84)
    patch.set_edgecolor("#2C3E50")

for idx, vals in enumerate(box_data, start=1):
    # Plot in-range observations with subtle horizontal jitter
    in_range = vals[vals <= Y_CAP_LOS]
    above = vals[vals > Y_CAP_LOS]
    jitter = rng.normal(0, 0.065, size=len(in_range))
    ax1.scatter(
        np.full(len(in_range), idx) + jitter, in_range,
        s=12, color="#2C3E50", alpha=0.24, edgecolors="none", zorder=2,
    )
    # Flag any extreme off-scale stays cleanly at y = Y_CAP_LOS instead of stretching the axis
    if len(above) > 0:
        above_str = ", ".join(f"{v:.0f}d" for v in np.sort(above))
        ax1.annotate(
            f"↑ {len(above)} stay(s) >50d ({above_str})",
            xy=(idx, Y_CAP_LOS - 0.5),
            xytext=(idx - 0.15, Y_CAP_LOS - 0.5),
            ha="right", va="center", fontsize=7.8, fontweight="bold", color=RED,
            bbox=dict(facecolor="#FDEDEC", edgecolor=RED, linewidth=0.6, pad=2.0),
            zorder=6,
        )

    # Place median summary badges in a clean aligned top row (zero overlap with dots/whiskers)
    med = np.median(vals)
    ax1.text(
        idx, Y_LIM_LOS - 3.0, f"Med {med:.1f}d",
        ha="center", va="center", fontsize=8.6, fontweight="bold", color="#1F2937",
        bbox=dict(facecolor="#F4F6F7", edgecolor="#BDC3C7", linewidth=0.7, boxstyle="round,pad=0.25"),
        zorder=6,
    )

ax1.set_xticks(np.arange(1, 5))
ax1.set_xticklabels(q_tick_labels, fontsize=8.4)
ax1.set_ylim(0, Y_LIM_LOS)
ax1.set_ylabel("Hospital Length of Stay (Days)")
ax1.set_title(f"LOS Distribution by NT-proBNP Quartile (Kruskal-Wallis {fmt_p_label(kw_los_p)})", fontsize=10.2)
ax1.grid(True, axis="y", linestyle=":", alpha=0.5)
ax1.spines[["top", "right"]].set_visible(False)

# Panel B: Continuous log-scale scatter + log-linear fitted trend (matching y-axis scale)
is_cens = df_ana["adm_ntprobnp_is_censored"].values
in_range_mask = df_ana["los_days_exact"].values <= Y_CAP_LOS

ax2.scatter(
    df_ana.loc[(~is_cens) & in_range_mask, "adm_ntprobnp_pg_ml"],
    df_ana.loc[(~is_cens) & in_range_mask, "los_days_exact"],
    s=20, color=NAVY, alpha=0.42, edgecolors="none", label="Measured NT-proBNP", zorder=3,
)
if (is_cens & in_range_mask).any():
    ax2.scatter(
        df_ana.loc[is_cens & in_range_mask, "adm_ntprobnp_pg_ml"],
        df_ana.loc[is_cens & in_range_mask, "los_days_exact"],
        s=58, marker="^", color=RED, edgecolors="white", linewidth=0.7,
        label=f"Assay ceiling >35,000 (n={int(is_cens.sum())})", zorder=5,
    )

# Fit unadjusted log-linear trend on ALL 479 stays (including >50d outliers)
x_grid = np.geomspace(df_ana["adm_ntprobnp_pg_ml"].min(), df_ana["adm_ntprobnp_pg_ml"].max(), 200)
unadj_los = sm.OLS(df_ana["log_los_days"], sm.add_constant(df_ana["log2_adm_ntprobnp"])).fit()
y_pred = np.exp(unadj_los.params["const"] + unadj_los.params["log2_adm_ntprobnp"] * np.log2(x_grid))
ax2.plot(x_grid, y_pred, color=RED, linewidth=2.3, label=f"Log-linear fit (all n={len(df_ana)}, ρ={rho_los:.2f})", zorder=4)

# Note off-scale points in Panel B too so both panels share an identical 0–58.5 day y-scale
n_above_all = int((~in_range_mask).sum())
if n_above_all > 0:
    max_los_val = float(df_ana["los_days_exact"].max())
    ax2.text(
        0.98, 0.96, f"Note: {n_above_all} stays >50d (max {max_los_val:.1f}d)\nincluded in model fit, omitted above axis cap",
        transform=ax2.transAxes, ha="right", va="top", fontsize=7.6, color="#555555",
        bbox=dict(facecolor="white", edgecolor="#D5D8DC", alpha=0.9, pad=2.5),
    )

ax2.set_xscale("log")
ax2.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x):,}" if x >= 1 else f"{x:g}"))
ax2.xaxis.set_minor_formatter(NullFormatter())
ax2.set_ylim(0, Y_LIM_LOS)
ax2.set_xlabel("Admission NT-proBNP (pg/mL, log scale)")
ax2.set_ylabel("Hospital Length of Stay (Days)")
ax2.set_title(f"Continuous Relationship (Spearman ρ = {rho_los:.3f}, {fmt_p_label(p_rho_los)})", fontsize=10.2)
ax2.legend(frameon=True, facecolor="white", framealpha=0.92, edgecolor="#D5D8DC", loc="upper left", fontsize=8.3)
ax2.grid(True, linestyle=":", alpha=0.5)
ax2.spines[["top", "right"]].set_visible(False)

fig.tight_layout(rect=[0, 0, 1, 0.93])
for ext in ("svg", "pdf"):
    out_p = FIG_DIR / f"hf_01_los_by_ntprobnp.{ext}"
    fig.savefig(out_p, format=ext, bbox_inches="tight", pad_inches=0.25)
    print(f"Exported polished vector figure: {out_p}")
plt.close(fig)


# ----------------------------------------------------------------------
#---- FIGURE 2: 30-Day Readmission Rate by Quartile + Unobscured Serial Trajectory
# ----------------------------------------------------------------------
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.5), dpi=150)
fig.suptitle(
    f"30-Day All-Cause Readmission Risk & In-Hospital NT-proBNP Trajectory (n = {len(df_readm)} Eligible Stays)",
    fontsize=13, fontweight="bold", y=0.98,
)

# Panel A: 30-day readmission % per quartile with 95% Wilson CIs
xq = np.arange(len(QUARTILE_LABELS))
rates = df_readm_by_q["rate_pct"].values
yerr_low = rates - df_readm_by_q["ci_low_pct"].values
yerr_high = df_readm_by_q["ci_high_pct"].values - rates
overall_rate = 100.0 * df_readm["readm_30d_y"].mean()

# Draw overall reference line BEHIND bars & labels (zorder=1)
ax1.axhline(overall_rate, linestyle="--", color="#666666", linewidth=1.2, zorder=1)
# Place Overall callout cleanly to the right of the Q4 bar (never overlapping dark red Q4)
ax1.text(
    3.42, overall_rate, f"Overall\n({overall_rate:.1f}%)",
    ha="left", va="center", fontsize=8.0, fontweight="bold", color="#444444",
    bbox=dict(facecolor="white", edgecolor="#CCCCCC", linewidth=0.6, pad=2.0),
    zorder=5,
)

ax1.bar(xq, rates, width=0.56, color=Q_COLORS, alpha=0.88, edgecolor="#2C3E50", linewidth=0.7, zorder=3)
ax1.errorbar(
    xq, rates, yerr=[yerr_low, yerr_high],
    fmt="none", ecolor="#1F2937", elinewidth=1.4, capsize=4, zorder=4,
)

for i, r in df_readm_by_q.iterrows():
    # If the top of the error bar sits just below the 9.7% dashed line (Q1/Q2), lift the
    # text slightly above the dashed line so the line NEVER cuts through the numbers.
    y_text = r["ci_high_pct"] + 0.9
    if abs(y_text - overall_rate) < 2.2:
        y_text = overall_rate + 1.3
    ax1.text(
        i, y_text,
        f"{r['rate_pct']:.1f}%\n({int(r['n_readmitted'])}/{int(r['n_eligible'])})",
        ha="center", va="bottom", fontsize=8.4, fontweight="bold", color="#1F2937",
        bbox=dict(facecolor="white", edgecolor="none", alpha=0.88, pad=1.0),
        zorder=6,
    )

ax1.set_xticks(xq)
ax1.set_xticklabels(q_tick_labels, fontsize=8.4)
ax1.set_xlim(-0.55, 3.98)  # Room on right for the Overall (9.7%) badge
ax1.set_ylabel("30-Day All-Cause Readmission Rate (%)")
ax1.set_ylim(0, max(34.5, df_readm_by_q["ci_high_pct"].max() * 1.24))
ax1.set_title(f"Readmission by Admission NT-proBNP Quartile (χ² {fmt_p_label(p_chi2_readm)})", fontsize=10.2)
ax1.grid(True, axis="y", linestyle=":", alpha=0.5)
ax1.spines[["top", "right"]].set_visible(False)

# Panel B: Unobscured Strip Plot of Serial In-Hospital NT-proBNP Change
# WHY NO BOXPLOT HERE: IQR is only 0.1 percentage points (-57.8% to -57.7%), so a
# boxplot collapses into a flat bar that slices right across the scatter dots.
# Instead we spread points across a wide uniform horizontal strip (keeping exact y-values)
# and place the median diamond cleanly OFFSET to the right of each dot cloud.
serial_groups = [(chg_no.values, TEAL), (chg_yes.values, RED)]

for pos_i, (vals, col) in enumerate(serial_groups, start=1):
    # Uniform horizontal jitter spreads dots evenly across ±0.17 so individual stays stay visible
    x_jitter = rng.uniform(-0.17, 0.17, size=len(vals))
    ax2.scatter(
        np.full(len(vals), pos_i) + x_jitter, vals,
        s=26, color=col, alpha=0.45, edgecolors="white", linewidth=0.45, zorder=3,
    )

    # Offset median diamond marker + short leader tick cleanly BESIDE the dot cloud (zero overlap!)
    med = float(np.median(vals))
    x_med = pos_i + 0.25
    ax2.plot([pos_i + 0.19, x_med], [med, med], color="#1F2937", linewidth=1.2, zorder=4)
    ax2.scatter(
        [x_med], [med],
        marker="D", s=46, color=col, edgecolors="#1F2937", linewidth=1.0, zorder=5,
        label="Group median" if pos_i == 1 else None,
    )
    # Place bold median label in the wide open band between -35% and -57.8%
    ax2.text(
        pos_i, -47.5, f"Med {med:+.1f}%\n(IQR {np.percentile(vals, 25):.1f} to {np.percentile(vals, 75):.1f}%)",
        ha="center", va="center", fontsize=8.1, fontweight="bold", color="#1F2937",
        bbox=dict(facecolor="white", edgecolor="#D5D8DC", alpha=0.92, boxstyle="round,pad=0.25"),
        zorder=6,
    )

# Subtle callout explaining the two discrete synthetic data bands (-35.0% and -57.8%)
ax2.text(
    1.5, -18.5,
    "Discrete synthetic-data bands:\n• −35.0% (1 follow-up draw: ×0.65)\n• −57.8% (2 follow-up draws: ×0.65²)",
    ha="center", va="center", fontsize=8.0, color="#4B5563",
    bbox=dict(facecolor="#F8F9F9", edgecolor="#D5D8DC", boxstyle="round,pad=0.35"),
    zorder=5,
)

ax2.axhline(0, linestyle="--", color="#555555", linewidth=1.1, zorder=2)
ax2.set_xlim(0.55, 2.55)
ax2.set_ylim(-63, 4)
ax2.set_xticks([1, 2])
ax2.set_xticklabels([f"Not Readmitted\n(n={len(chg_no)})", f"Readmitted ≤30d\n(n={len(chg_yes)})"], fontsize=9.2)
ax2.set_ylabel("In-Hospital NT-proBNP Change (%, Adm → Last)")
ax2.set_title(f"In-Hospital Decongestion Trajectory (Mann-Whitney {fmt_p_label(p_mwu_chg)})", fontsize=10.2)
ax2.grid(True, axis="y", linestyle=":", alpha=0.5)
ax2.spines[["top", "right"]].set_visible(False)

fig.tight_layout(rect=[0, 0, 1, 0.93])
for ext in ("svg", "pdf"):
    out_p = FIG_DIR / f"hf_02_readmission_and_trajectory.{ext}"
    fig.savefig(out_p, format=ext, bbox_inches="tight", pad_inches=0.25)
    print(f"Exported polished vector figure: {out_p}")
plt.close(fig)


# ----------------------------------------------------------------------
#---- FIGURE 3: Multivariable Forest Plot (Clean Octave Log Ticks + Rotated Labels)
# ----------------------------------------------------------------------
PRETTY_LABELS = {
    "log2_adm_ntprobnp": "Admission NT-proBNP\n(per 2× doubling)",
    "age_10yr":          "Age (per +10 years)",
    "is_female":         "Female sex (vs. Male)",
    "egfr_10unit":       "eGFR (per +10 mL/min)",
    "is_nyha_iv_num":    "NYHA Class IV (vs. III)",
    "is_hd_num":         "Primary HF (HD vs. ND)",
    "is_emerg_num":      "Emergency admission",
}

los_plot_df = df_los_coef[df_los_coef["term"].isin(LOS_PREDICTORS)].copy()
los_plot_df["label"] = los_plot_df["term"].map(PRETTY_LABELS)
los_plot_df = los_plot_df.iloc[::-1].reset_index(drop=True)

rdm_plot_df = df_readm_coef[df_readm_coef["term"].isin(READM_PREDICTORS)].copy()
rdm_plot_df["label"] = rdm_plot_df["term"].map(PRETTY_LABELS)
rdm_plot_df = rdm_plot_df.iloc[::-1].reset_index(drop=True)

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.2, 5.8), dpi=150)
fig.suptitle(
    "Multivariable Confounder-Adjusted Models (Patient-Clustered 95% CIs)",
    fontsize=13, fontweight="bold", y=0.98,
)

# Left panel: Adjusted % Change in LOS (0% = null effect)
y1 = np.arange(len(los_plot_df))
for idx, r in los_plot_df.iterrows():
    col = RED if r["term"] == "log2_adm_ntprobnp" else (NAVY if r["p_value"] < 0.05 else SLATE)
    ax1.errorbar(
        r["pct_change_los"], idx,
        xerr=[[r["pct_change_los"] - r["ci_low_pct"]], [r["ci_high_pct"] - r["pct_change_los"]]],
        fmt="o", color=col, markersize=7, elinewidth=2.0, capsize=3.5, zorder=4,
    )
    ax1.text(
        r["ci_high_pct"] + 2.0, idx,
        f"{r['pct_change_los']:+.1f}% [{r['ci_low_pct']:+.1f}, {r['ci_high_pct']:+.1f}] ({fmt_p_label(r['p_value'])})",
        va="center", ha="left", fontsize=8.0, color="#1F2937",
        bbox=dict(facecolor="white", edgecolor="none", alpha=0.80, pad=0.8),
        zorder=5,
    )

ax1.axvline(0.0, linestyle="--", color="#444444", linewidth=1.2, zorder=2)
ax1.set_yticks(y1)
ax1.set_yticklabels(los_plot_df["label"], fontsize=8.8)
ax1.set_xlabel("Adjusted % Change in Length of Stay (95% CI)")
ax1.set_title(f"Outcome A: Log-LOS OLS (n={int(los_model.nobs)}, Adj R²={los_model.rsquared_adj:.2f})", fontsize=10.3)
xmin1 = min(-58.0, float(los_plot_df["ci_low_pct"].min()) - 6.0)
xmax1 = max(72.0, float(los_plot_df["ci_high_pct"].max()) + 52.0)
ax1.set_xlim(xmin1, xmax1)
ax1.grid(True, axis="x", linestyle=":", alpha=0.5)
ax1.spines[["top", "right"]].set_visible(False)

# Right panel: Adjusted Odds Ratios for 30-Day Readmission (log scale, clean octave ticks)
y2 = np.arange(len(rdm_plot_df))
for idx, r in rdm_plot_df.iterrows():
    col = RED if r["term"] == "log2_adm_ntprobnp" else (NAVY if r["p_value"] < 0.05 else SLATE)
    ax2.errorbar(
        r["odds_ratio"], idx,
        xerr=[[r["odds_ratio"] - r["ci_low_or"]], [r["ci_high_or"] - r["odds_ratio"]]],
        fmt="s", color=col, markersize=7, elinewidth=2.0, capsize=3.5, zorder=4,
    )
    ax2.text(
        r["ci_high_or"] * 1.12, idx,
        f"OR {r['odds_ratio']:.2f} [{r['ci_low_or']:.2f}, {r['ci_high_or']:.2f}] ({fmt_p_label(r['p_value'])})",
        va="center", ha="left", fontsize=8.0, color="#1F2937",
        bbox=dict(facecolor="white", edgecolor="none", alpha=0.80, pad=0.8),
        zorder=5,
    )

ax2.axvline(1.0, linestyle="--", color="#444444", linewidth=1.2, zorder=2)
ax2.set_xscale("log")

# Explicitly define evenly spaced octave ticks and suppress all cluttered minor log ticks
or_ticks = [0.25, 0.5, 1.0, 2.0, 4.0, 8.0]
ax2.xaxis.set_major_locator(FixedLocator(or_ticks))
ax2.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}"))
ax2.xaxis.set_minor_locator(NullLocator())
ax2.xaxis.set_minor_formatter(NullFormatter())
plt.setp(ax2.get_xticklabels(), rotation=30, ha="right", fontsize=8.8)

ax2.set_yticks(y2)
ax2.set_yticklabels(rdm_plot_df["label"], fontsize=8.8)
ax2.set_xlabel("Adjusted Odds Ratio for 30-Day Readmission (log scale, 95% CI)")
ax2.set_title(f"Outcome B: Multivariable Logit (n={int(readm_model.nobs)}, AUC={auc_readm_mv:.3f})", fontsize=10.3)
ax2.set_xlim(0.22, max(16.0, float(rdm_plot_df["ci_high_or"].max()) * 5.2))
ax2.grid(True, axis="x", linestyle=":", alpha=0.5)
ax2.spines[["top", "right"]].set_visible(False)

fig.tight_layout(rect=[0, 0, 1, 0.93], w_pad=2.8)
for ext in ("svg", "pdf"):
    out_p = FIG_DIR / f"hf_03_multivariable_forest_plot.{ext}"
    fig.savefig(out_p, format=ext, bbox_inches="tight", pad_inches=0.25)
    print(f"Exported polished vector figure: {out_p}")
plt.close(fig)


# ----------------------------------------------------------------------
# FIGURE 4 (NEW): ROC Curve Comparison for 30-Day All-Cause Readmission
# ----------------------------------------------------------------------
# Compute exact ROC curves for all 4 predictors/models using in-memory data from Cell 5
fpr_mv, tpr_mv, _, auc_mv_c = compute_roc_curve(readm_model.model.endog, readm_model.predict())
fpr_adm, tpr_adm, thr_adm, auc_adm_c = compute_roc_curve(df_readm["readm_30d_y"], df_readm["adm_ntprobnp_pg_ml"])
fpr_last, tpr_last, _, auc_last_c = compute_roc_curve(sub_serial["readm_30d_y"], sub_serial["last_ntprobnp_pg_ml"])
fpr_chg, tpr_chg, _, auc_chg_c = compute_roc_curve(sub_serial["readm_30d_y"], sub_serial["ntprobnp_pct_change"])

# Locate optimal screening cutoff on Admission NT-proBNP via Youden's J (max Sensitivity + Specificity - 1)
j_idx = int(np.argmax(tpr_adm - fpr_adm))
opt_thr = float(thr_adm[j_idx])
opt_sens = float(tpr_adm[j_idx]) * 100.0
opt_spec = (1.0 - float(fpr_adm[j_idx])) * 100.0

fig, ax = plt.subplots(figsize=(7.6, 6.4), dpi=150)

ax.plot(
    fpr_mv, tpr_mv, color=NAVY, linewidth=2.5, zorder=4,
    label=f"Multivariable Logit (5 predictors, n={int(readm_model.nobs)}) — AUC = {auc_mv_c:.3f}",
)
ax.plot(
    fpr_adm, tpr_adm, color=RED, linewidth=2.4, zorder=5,
    label=f"Admission NT-proBNP alone (n={len(df_readm)}) — AUC = {auc_adm_c:.3f}",
)
ax.plot(
    fpr_last, tpr_last, color=TEAL, linewidth=1.8, linestyle="--", zorder=3,
    label=f"Last In-Hospital NT-proBNP (n={len(sub_serial)}) — AUC = {auc_last_c:.3f}",
)
ax.plot(
    fpr_chg, tpr_chg, color=SLATE, linewidth=1.6, linestyle=":", zorder=2,
    label=f"In-Hospital % Change (n={len(sub_serial)}) — AUC = {auc_chg_c:.3f}",
)
ax.plot([0, 1], [0, 1], color="#99A3A4", linewidth=1.2, linestyle="--", zorder=1, label="Random Chance — AUC = 0.500")

# Highlight Youden optimal cutoff on the Admission NT-proBNP curve
ax.scatter(
    [fpr_adm[j_idx]], [tpr_adm[j_idx]],
    marker="*", s=160, color=AMBER, edgecolors="#1F2937", linewidth=0.9, zorder=6,
)
ax.annotate(
    f"Optimal cutoff (Youden J)\n≥ {opt_thr:,.0f} pg/mL\nSens {opt_sens:.0f}% | Spec {opt_spec:.0f}%",
    xy=(fpr_adm[j_idx], tpr_adm[j_idx]),
    xytext=(min(0.62, fpr_adm[j_idx] + 0.14), max(0.38, tpr_adm[j_idx] - 0.16)),
    fontsize=8.3, fontweight="bold", color="#1F2937",
    bbox=dict(facecolor="#FEF9E7", edgecolor=AMBER, linewidth=0.9, boxstyle="round,pad=0.3"),
    arrowprops=dict(arrowstyle="->", color="#1F2937", lw=1.1),
    zorder=7,
)

ax.set_xlim(-0.02, 1.02)
ax.set_ylim(-0.02, 1.02)
ax.set_aspect("equal", adjustable="box")
ax.set_xlabel("1 − Specificity (False Positive Rate)")
ax.set_ylabel("Sensitivity (True Positive Rate)")
ax.set_title(
    "30-Day Readmission Discrimination (ROC Curves):\nAdmission NT-proBNP Drives Predictive Power",
    fontsize=11.5, fontweight="bold", pad=12,
)
ax.legend(frameon=True, facecolor="white", framealpha=0.95, edgecolor="#D5D8DC", loc="lower right", fontsize=8.2)
ax.grid(True, linestyle=":", alpha=0.55)
ax.spines[["top", "right"]].set_visible(False)

fig.tight_layout()
for ext in ("svg", "pdf"):
    out_p = FIG_DIR / f"hf_04_roc_curves.{ext}"
    fig.savefig(out_p, format=ext, bbox_inches="tight", pad_inches=0.25)
    print(f"Exported polished vector figure: {out_p}")
plt.close(fig)

# Mirror all research figures (.svg & .pdf) to OneDrive\Figures if present locally
mirrored_fig = mirror_to_onedrive(FIG_DIR, subdir="Figures")
if mirrored_fig:
    print(f"Mirrored Heart Failure figures to OneDrive: {mirrored_fig}")
