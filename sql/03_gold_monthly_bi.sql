-- =====================================================================
-- FILE: sql/03_gold_monthly_bi.sql
-- PHASE 3 (Part A): BI Semantic Layer — Standard-Monatsbericht (Case Part 3)
--
-- BUILDS 2 OBJECTS IN SCHEMA `gold`:
--   1. gold.fact_bi_inpatient_case : 1 row per completed inpatient billing case
--                                    with discharge month, discharging department,
--                                    emergency flag, and current DRG metrics.
--   2. gold.v_monthly_bi_kpis      : Monthly KPI view by (discharge_month,
--                                    hospital, department) outputting BOTH ratios
--                                    AND additive numerators/denominators for
--                                    exact rollups in Plotly / Streamlit / Superset.
--
-- BUSINESS RULES (TRANSPARENT):
--   - Grain ("Was ist ein Fall?"): 1 completed inpatient billing case
--     (case_kind = 1, status IN (2=kodiert, 3=abgerechnet), has_current_drg = true).
--     Excludes cancelled cases (status=4), still-active inpatients (status=1),
--     and outpatient/emergency cases (case_kind != 1).
--   - Time axis: Discharge month (Entlassungsmonat) of the final stay in the case
--     (standard German §21 KHEntgG controlling convention).
--   - Department attribution: Discharging department (entlassende Fachabteilung)
--     from stay_unit_movement of the final stay (avoids multi-parent IMC ward fan-out).
--   - Fallzusammenführung (FZF): Multiple stays in 1 billing case count as 1 Fall;
--     discharge month/dept come from the LAST stay, admission_cause from the FIRST stay.
-- =====================================================================
-- cell-190

-- %% build_gold_bi_inpatient_case
-- CASCADE drops any dependent view (like gold.v_monthly_bi_kpis) automatically
-- before rebuilding the base table, keeping re-runs 100% idempotent.
DROP TABLE IF EXISTS gold.fact_bi_inpatient_case CASCADE;

CREATE TABLE gold.fact_bi_inpatient_case AS
WITH case_first_stay AS (
    -- For each active billing case, pick the FIRST stay chronologically
    -- (captures the initial admission_cause, e.g., Emergency 'N' vs. Referral 'E')
    SELECT
        finance_case_id,
        admission_cause AS initial_admission_cause,
        admitted_at_local AS first_admitted_at_local
    FROM (
        SELECT
            b.finance_case_id,
            s.admission_cause,
            s.admitted_at_local,
            ROW_NUMBER() OVER (
                PARTITION BY b.finance_case_id
                ORDER BY s.admitted_at_utc ASC NULLS LAST, b.stay_id::text ASC
            ) AS rn
        FROM silver.bridge_stay_finance_case b
        JOIN silver.fact_stay s ON b.stay_id = s.stay_id
        WHERE NOT b.is_cancelled_case
    ) x
    WHERE rn = 1
),
case_last_stay AS (
    -- For each active billing case, pick the LAST stay chronologically
    -- (captures the German §301 controlling anchors: discharge_month, entlassende Fachabteilung)
    SELECT
        finance_case_id,
        stay_id                  AS final_stay_id,
        clinic_short_name,
        discharge_dept_unit_id   AS department_unit_id,
        discharge_dept_name      AS department_name,
        discharge_dept_code_301  AS fachabteilung_code_301,
        discharged_at_local      AS final_discharged_at_local,
        discharge_month,
        discharge_reason         AS final_discharge_reason,
        is_in_hospital_death,
        n_stays_in_case,
        is_fallzusammenfuehrung,
        link_source
    FROM (
        SELECT
            b.finance_case_id,
            b.stay_id,
            s.clinic_short_name,
            s.discharge_dept_unit_id,
            s.discharge_dept_name,
            s.discharge_dept_code_301,
            s.discharged_at_local,
            s.discharge_month,
            s.discharge_reason,
            s.is_in_hospital_death,
            b.n_stays_in_case,
            b.is_fallzusammenfuehrung,
            b.link_source,
            ROW_NUMBER() OVER (
                PARTITION BY b.finance_case_id
                ORDER BY s.discharged_at_utc DESC NULLS LAST, s.admitted_at_utc DESC NULLS LAST, b.stay_id::text DESC
            ) AS rn
        FROM silver.bridge_stay_finance_case b
        JOIN silver.fact_stay s ON b.stay_id = s.stay_id
        WHERE NOT b.is_cancelled_case
    ) y
    WHERE rn = 1
)
SELECT
    fc.finance_case_id,
    fc.case_number,
    fc.master_person_id,
    fc.clinic_unit_id,
    fc.clinic_name,
    cls.clinic_short_name,
    fc.hospital_ik,
    cls.department_unit_id,
    cls.department_name,
    cls.fachabteilung_code_301,
    cls.discharge_month,                                        -- First day of discharge month (DATE)
    EXTRACT(YEAR FROM cls.discharge_month)::int  AS discharge_year,
    TO_CHAR(cls.discharge_month, 'YYYY-MM')      AS discharge_ym, -- Readable '2025-01' label for charts
    cfs.first_admitted_at_local,
    cls.final_discharged_at_local,
    cfs.initial_admission_cause,
    (cfs.initial_admission_cause = 'N')          AS is_emergency_admission,
    cls.final_discharge_reason,
    COALESCE(cls.is_in_hospital_death, false)    AS is_in_hospital_death,
    fc.case_status,                                             -- 2=kodiert, 3=abgerechnet
    fc.case_status_label,
    (fc.case_status = 3)                         AS is_billed,
    COALESCE(cls.n_stays_in_case, 1)             AS n_stays_in_case,
    COALESCE(cls.is_fallzusammenfuehrung, false) AS is_fallzusammenfuehrung,
    cls.link_source,
    -- G-DRG controlling metrics (already filtered to is_current = true in silver.fact_finance_case)
    fc.drg_code,
    fc.mdc,
    fc.relative_weight,
    fc.effective_weight,
    fc.drg_los_days,
    fc.drg_mean_los,
    fc.lower_los_limit,
    fc.upper_los_limit,
    -- Operational outlier flags relative to DRG Grenzverweildauern (uGVD / oGVD)
    (fc.drg_los_days < fc.lower_los_limit)       AS is_short_stay_ugvd,
    (fc.drg_los_days > fc.upper_los_limit)       AS is_long_stay_ogvd,
    fc.revenue_eur,
    fc.coverage_type,
    fc.insurer_name
FROM silver.fact_finance_case fc
LEFT JOIN case_first_stay cfs ON fc.finance_case_id = cfs.finance_case_id
LEFT JOIN case_last_stay  cls ON fc.finance_case_id = cls.finance_case_id
WHERE fc.is_coded_or_billed_inpatient            -- case_kind = 1 AND status IN (2, 3)
  AND fc.has_current_drg;                        -- Guarantees valid DRG weight, mean_los & revenue

ALTER TABLE gold.fact_bi_inpatient_case ADD PRIMARY KEY (finance_case_id);


-- %% build_gold_v_monthly_bi_kpis
-- GRAIN: 1 row per (discharge_month, clinic_name, department_name).
-- DESIGN PRINCIPLE (NO AVERAGE-OF-AVERAGES BUG):
--   Every ratio KPI (CMI, LOS-Index, Revenue/Case, Emergency %, Billed %) is accompanied
--   by its raw additive numerator & denominator (SUM / COUNT) so Python/Streamlit/Superset
--   can roll up across any subset of months, departments, or hospitals with exact math.
CREATE OR REPLACE VIEW gold.v_monthly_bi_kpis AS
SELECT
    discharge_month,
    discharge_ym,
    discharge_year,
    clinic_unit_id,
    clinic_name,
    clinic_short_name,
    hospital_ik,
    department_unit_id,
    department_name,
    fachabteilung_code_301,

    -- -----------------------------------------------------------------
    -- 1. ADDITIVE BUILDING BLOCKS (for mathematically exact rollups)
    -- -----------------------------------------------------------------
    COUNT(*)::int                                                   AS n_cases,             -- Fallzahl
    SUM(effective_weight)::numeric(12, 3)                           AS sum_case_mix,        -- Total Case Mix (CM)
    SUM(drg_los_days)::numeric(12, 2)                               AS sum_los_days,        -- Total actual LOS days
    SUM(drg_mean_los)::numeric(12, 2)                               AS sum_mean_los,        -- Total expected DRG mVWD
    SUM(revenue_eur)::numeric(14, 2)                                AS sum_revenue_eur,     -- Total DRG revenue (€)
    COUNT(*) FILTER (WHERE is_emergency_admission)::int             AS n_emergency_cases,
    COUNT(*) FILTER (WHERE is_billed)::int                          AS n_billed_cases,
    COUNT(*) FILTER (WHERE is_in_hospital_death)::int               AS n_in_hospital_deaths,
    COUNT(*) FILTER (WHERE is_fallzusammenfuehrung)::int            AS n_fzf_cases,
    COUNT(*) FILTER (WHERE is_short_stay_ugvd)::int                 AS n_short_stay_ugvd,
    COUNT(*) FILTER (WHERE is_long_stay_ogvd)::int                  AS n_long_stay_ogvd,

    -- -----------------------------------------------------------------
    -- 2. PRE-COMPUTED MONTHLY KPIs AT (MONTH x HOSPITAL x DEPT) GRAIN
    -- -----------------------------------------------------------------
    -- Mandatory KPI #1: Case Mix Index (CMI = Case Mix / Fallzahl)
    ROUND((SUM(effective_weight) / NULLIF(COUNT(*), 0))::numeric, 3)                AS cmi,

    -- Mandatory KPI #2: Actual Mean LOS vs. DRG Expected Mean LOS (mVWD) & VWD-Index
    ROUND((SUM(drg_los_days) / NULLIF(COUNT(*), 0))::numeric, 2)                    AS avg_los_days,
    ROUND((SUM(drg_mean_los) / NULLIF(COUNT(*), 0))::numeric, 2)                    AS avg_mean_los_days,
    ROUND(((SUM(drg_los_days) - SUM(drg_mean_los)) / NULLIF(COUNT(*), 0))::numeric, 2) AS avg_los_diff_days,
    ROUND((SUM(drg_los_days) / NULLIF(SUM(drg_mean_los), 0))::numeric, 3)           AS los_index,

    -- Extra KPI #4: Revenue per Case (Erlös pro Fall in €)
    ROUND((SUM(revenue_eur) / NULLIF(COUNT(*), 0))::numeric, 2)                     AS revenue_per_case_eur,

    -- Extra KPI #5: Emergency Admission Share (Notfallquote %)
    ROUND((100.0 * COUNT(*) FILTER (WHERE is_emergency_admission) / NULLIF(COUNT(*), 0))::numeric, 1)
                                                                                    AS emergency_rate_pct,

    -- Extra KPI #6: Billing Finalization Share (Abrechnungsquote %)
    ROUND((100.0 * COUNT(*) FILTER (WHERE is_billed) / NULLIF(COUNT(*), 0))::numeric, 1)
                                                                                    AS billed_rate_pct
FROM gold.fact_bi_inpatient_case
GROUP BY
    discharge_month,
    discharge_ym,
    discharge_year,
    clinic_unit_id,
    clinic_name,
    clinic_short_name,
    hospital_ik,
    department_unit_id,
    department_name,
    fachabteilung_code_301
ORDER BY
    discharge_month,
    clinic_name,
    department_name;


-- %% verify_gold_bi_integrity
-- Confirm 0 NULL discharge months / departments and check exact case conservation
SELECT
    COUNT(*)                                                AS total_bi_cases,
    COUNT(*) FILTER (WHERE discharge_month IS NULL)         AS missing_discharge_month,
    COUNT(*) FILTER (WHERE department_name IS NULL)         AS missing_department,
    COUNT(*) FILTER (WHERE link_source = 'fallback_person_ik_time') AS cases_recovered_by_fallback,
    COUNT(*) FILTER (WHERE is_fallzusammenfuehrung)         AS fzf_cases,
    MIN(discharge_ym)                                       AS first_month,
    MAX(discharge_ym)                                       AS last_month
FROM gold.fact_bi_inpatient_case;


-- %% summary_by_hospital
-- High-level benchmark across all 4 hospitals (exact ratio rollup from gold.v_monthly_bi_kpis)
SELECT
    clinic_name,
    SUM(n_cases)                                                            AS fallzahl,
    ROUND(SUM(sum_case_mix) / NULLIF(SUM(n_cases), 0), 3)                   AS cmi,
    ROUND(SUM(sum_los_days) / NULLIF(SUM(n_cases), 0), 2)                   AS avg_los,
    ROUND(SUM(sum_mean_los) / NULLIF(SUM(n_cases), 0), 2)                   AS drg_mvwd,
    ROUND(SUM(sum_los_days) / NULLIF(SUM(sum_mean_los), 0), 3)              AS los_index,
    ROUND(SUM(sum_revenue_eur) / NULLIF(SUM(n_cases), 0), 0)                AS erloes_pro_fall,
    ROUND(100.0 * SUM(n_emergency_cases) / NULLIF(SUM(n_cases), 0), 1)      AS notfall_pct,
    ROUND(100.0 * SUM(n_billed_cases) / NULLIF(SUM(n_cases), 0), 1)         AS abgerechnet_pct
FROM gold.v_monthly_bi_kpis
GROUP BY clinic_name
ORDER BY fallzahl DESC;


-- %% summary_by_month
-- Monthly volume, CMI, LOS-Index & billing completion rate across the whole clinic group
-- (Highlights any operational coding/billing lag in the most recent months!)
SELECT
    discharge_ym,
    SUM(n_cases)                                                            AS fallzahl,
    ROUND(SUM(sum_case_mix) / NULLIF(SUM(n_cases), 0), 3)                   AS cmi,
    ROUND(SUM(sum_los_days) / NULLIF(SUM(sum_mean_los), 0), 3)              AS los_index,
    ROUND(SUM(sum_revenue_eur) / NULLIF(SUM(n_cases), 0), 0)                AS erloes_pro_fall,
    ROUND(100.0 * SUM(n_billed_cases) / NULLIF(SUM(n_cases), 0), 1)         AS abgerechnet_pct
FROM gold.v_monthly_bi_kpis
GROUP BY discharge_ym
ORDER BY discharge_ym;


-- %% summary_by_hospital_dept
-- Department-level benchmark across all 4 hospitals to spot outliers before charting
SELECT
    clinic_short_name                                                       AS haus,
    department_name                                                         AS fachabteilung,
    SUM(n_cases)                                                            AS fallzahl,
    ROUND(SUM(sum_case_mix) / NULLIF(SUM(n_cases), 0), 3)                   AS cmi,
    ROUND(SUM(sum_los_days) / NULLIF(SUM(n_cases), 0), 2)                   AS avg_los,
    ROUND(SUM(sum_mean_los) / NULLIF(SUM(n_cases), 0), 2)                   AS drg_mvwd,
    ROUND(SUM(sum_los_days) / NULLIF(SUM(sum_mean_los), 0), 3)              AS los_index,
    ROUND(100.0 * SUM(n_emergency_cases) / NULLIF(SUM(n_cases), 0), 1)      AS notfall_pct
FROM gold.v_monthly_bi_kpis
GROUP BY clinic_short_name, department_name
ORDER BY clinic_short_name, fallzahl DESC;
