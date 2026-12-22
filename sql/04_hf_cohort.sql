-- =====================================================================
-- FILE: sql/04_hf_cohort.sql
-- PHASE 4 (Step 1): Heart Failure & Admission NT-proBNP Research Cohort
--
-- BUILDS 1 ANALYTICAL TABLE IN SCHEMA `gold` + 3 DIAGNOSTIC CHECKS:
--   1. gold.fact_hf_research_cohort : 1 row per completed inpatient Heart Failure
--                                     stay (`stay_id` grain), enriched with:
--        - Patient demographics & DQ flags (silver.dim_person)
--        - Clinical vs. Billing HF classification (HD vs. ND, NYHA III/IV)
--        - 30-day all-cause & HF-specific inpatient readmission (computed via
--          LEAD() across ALL real inpatient stays of each master_person_id)
--        - Key clinical comorbidities (AFib, CAD, HTN, Diabetes, CKD, COPD)
--        - Admission & discharge-proximal NT-proBNP + Creatinine & key labs
--        - Admission vital signs (SBP, HR, SpO2, Weight)
--
-- WHY PHYSICAL `stay_id` GRAIN (NOT `finance_case_id`):
--   In Part 3 (BI), we used billing-case grain so Fallzusammenführungen (FZF)
--   were not double-counted in DRG revenue. In Part 4 (Clinical Research),
--   an FZF literally occurs when a patient is readmitted quickly — so we MUST
--   use physical `stay_id` grain to measure true LOS and true 30-day readmissions!
-- =====================================================================


-- %% build_gold_hf_research_cohort
DROP TABLE IF EXISTS gold.fact_hf_research_cohort;

CREATE TABLE gold.fact_hf_research_cohort AS
WITH hf_diag_per_stay AS (
    -- Identify every stay with a CONFIRMED Heart Failure diagnosis (ICD-10-GM I50.*,
    -- certainty = 'G') in either clinical_db or finance_db.
    -- Keep both sources visible so we can verify 100% agreement between clinical & billing.
    -- Tricks used in aggregation:
    --   - MIN(diag_type): alphabetically 'HD' < 'ND', so if a stay has both, 'HD' wins.
    --   - MAX(icd_code_clean): 'I50.14' (NYHA IV) > 'I50.13' (NYHA III), so higher NYHA wins.
    SELECT
        stay_id,
        BOOL_OR(source_system = 'clinical')                                          AS has_clinical_hf,
        BOOL_OR(source_system = 'finance_coded')                                     AS has_finance_hf,
        MIN(diag_type)      FILTER (WHERE source_system = 'clinical')                AS clinical_hf_diag_type,
        MIN(diag_type)      FILTER (WHERE source_system = 'finance_coded')           AS finance_hf_diag_type,
        -- Prefer billing HD/ND when present (official §301 Hauptdiagnose), else clinical
        COALESCE(
            MIN(diag_type)  FILTER (WHERE source_system = 'finance_coded'),
            MIN(diag_type)  FILTER (WHERE source_system = 'clinical')
        )                                                                            AS hf_diag_type,
        MAX(icd_code_clean)                                                          AS hf_icd_code,
        CASE MAX(icd_code_clean)
            WHEN 'I50.14' THEN 'NYHA IV (I50.14)'
            WHEN 'I50.13' THEN 'NYHA III (I50.13)'
            ELSE MAX(icd_code_clean)
        END                                                                          AS nyha_label
    FROM silver.fact_diagnosis
    WHERE stay_id IS NOT NULL
      AND is_confirmed                          -- certainty_code = 'G' (excludes suspected 'V' / excluded 'A')
      AND is_heart_failure_i50                  -- Normalized icd_code_clean LIKE 'I50%'
    GROUP BY stay_id
),
all_inpatient_stays AS (
    -- CRITICAL EPIDEMIOLOGY RULE FOR 30-DAY READMISSION:
    -- We MUST compute LEAD() across ALL real inpatient stays of a patient — NOT just
    -- Heart Failure stays, and INCLUDING still-active stays (stay_status = 3)!
    -- Why?
    --   1) All-cause readmission includes coming back for pneumonia, AKI, arrhythmia, etc.
    --   2) A patient discharged Sept 10 who is still admitted on Oct 1 (status = 3) WAS
    --      readmitted within 30 days; excluding active stays would miss that event.
    --   3) Outpatient visits (stay_type = 3) & ER visits without admission (stay_type = 6)
    --      are excluded because they are NOT inpatient hospital readmissions.
    SELECT
        s.stay_id,
        s.master_person_id,
        s.admitted_at_utc,
        s.discharged_at_utc,
        s.is_completed_inpatient,
        s.is_in_hospital_death,
        s.is_right_censored_30d,
        (hf.stay_id IS NOT NULL)                                                     AS is_hf_stay,
        -- Window function LEAD() looks forward 1 row per master_person_id (ordered by admission)
        -- to find the patient's NEXT inpatient admission timestamp and whether it was also HF.
        LEAD(s.stay_id)         OVER (PARTITION BY s.master_person_id ORDER BY s.admitted_at_utc, s.stay_id::text) AS next_inpatient_stay_id,
        LEAD(s.admitted_at_utc) OVER (PARTITION BY s.master_person_id ORDER BY s.admitted_at_utc, s.stay_id::text) AS next_inpatient_adm_utc,
        LEAD(hf.stay_id IS NOT NULL) OVER (PARTITION BY s.master_person_id ORDER BY s.admitted_at_utc, s.stay_id::text) AS next_inpatient_is_hf,
        -- Track chronological stay number per patient among HF stays (for index-stay sensitivity analysis)
        ROW_NUMBER() OVER (
            PARTITION BY s.master_person_id, (hf.stay_id IS NOT NULL)
            ORDER BY s.admitted_at_utc, s.stay_id::text
        )                                                                            AS hf_stay_seq_num
    FROM silver.fact_stay s
    LEFT JOIN hf_diag_per_stay hf ON s.stay_id = hf.stay_id
    WHERE s.stay_type = 1                       -- 1 = vollstationaer (true inpatient only)
      AND s.stay_status IN (3, 4, 5)            -- active (3), med closed (4), admin closed (5)
),
readmission_metrics AS (
    -- Calculate exact days from discharge to next inpatient admission.
    -- Note: We keep `is_readmitted_30d_all_cause` NULL (not False!) for patients who died
    --       in hospital (competing risk) or were discharged after 2026-09-01 (right-censored),
    --       making it impossible to accidentally include ineligible patients in the denominator.
    SELECT
        stay_id,
        hf_stay_seq_num,
        next_inpatient_stay_id,
        next_inpatient_adm_utc,
        next_inpatient_is_hf,
        CASE
            WHEN discharged_at_utc IS NOT NULL AND next_inpatient_adm_utc IS NOT NULL
            THEN ROUND((EXTRACT(EPOCH FROM (next_inpatient_adm_utc - discharged_at_utc)) / 86400.0)::numeric, 2)::double precision
        END                                                                          AS days_to_next_inpatient_adm,
        -- Eligibility flag for 30-day readmission outcome (survived discharge + full 30-day follow-up)
        (is_completed_inpatient AND NOT is_in_hospital_death AND NOT is_right_censored_30d)
                                                                                     AS is_eligible_30d_readmission,
        CASE
            WHEN NOT (is_completed_inpatient AND NOT is_in_hospital_death AND NOT is_right_censored_30d)
                THEN NULL
            WHEN next_inpatient_adm_utc IS NOT NULL
                 AND EXTRACT(EPOCH FROM (next_inpatient_adm_utc - discharged_at_utc)) / 86400.0 BETWEEN 0 AND 30
                THEN true
            ELSE false
        END                                                                          AS is_readmitted_30d_all_cause,
        CASE
            WHEN NOT (is_completed_inpatient AND NOT is_in_hospital_death AND NOT is_right_censored_30d)
                THEN NULL
            WHEN next_inpatient_adm_utc IS NOT NULL
                 AND COALESCE(next_inpatient_is_hf, false)
                 AND EXTRACT(EPOCH FROM (next_inpatient_adm_utc - discharged_at_utc)) / 86400.0 BETWEEN 0 AND 30
                THEN true
            ELSE false
        END                                                                          AS is_readmitted_30d_hf
    FROM all_inpatient_stays
    WHERE is_hf_stay
),
comorbidities_per_stay AS (
    -- Extract standard cardiovascular/metabolic/renal comorbidity indicators per stay
    -- from confirmed diagnoses (combining clinical & finance_coded so none are missed).
    SELECT
        stay_id,
        COUNT(DISTINCT icd_code_clean) FILTER (WHERE NOT is_heart_failure_i50)       AS n_other_confirmed_icds,
        BOOL_OR(icd_code_clean LIKE 'I48%')                                          AS comorb_afib,          -- Atrial fibrillation/flutter
        BOOL_OR(icd_code_clean ~ '^I2[0-5]')                                         AS comorb_cad,           -- Ischemic heart disease / CAD
        BOOL_OR(icd_code_clean ~ '^I1[0-5]')                                         AS comorb_hypertension,  -- Hypertension
        BOOL_OR(icd_code_clean ~ '^E1[0-4]')                                         AS comorb_diabetes,      -- Diabetes mellitus
        BOOL_OR(icd_code_clean LIKE 'N18%')                                          AS comorb_ckd,           -- Chronic kidney disease
        BOOL_OR(icd_code_clean LIKE 'J44%')                                          AS comorb_copd           -- COPD
    FROM silver.fact_diagnosis
    WHERE stay_id IS NOT NULL
      AND is_confirmed
    GROUP BY stay_id
),
ntprobnp_ranked AS (
    -- Rank all final harmonized NT-proBNP results per stay chronologically (ascending & descending)
    -- so we capture BOTH the earliest (admission) value AND the latest value (for serial change).
    -- Note: We do NOT hard-filter to <=24h here; instead we store `hours_since_admission`
    --       so we can inspect the real timing distribution before locking in our window cutoff.
    SELECT
        stay_id,
        value_std                                                                    AS ntprobnp_val,
        is_censored                                                                  AS ntprobnp_censored,
        censor_operator                                                              AS ntprobnp_censor_op,
        sending_lab                                                                  AS ntprobnp_sending_lab,
        dq_loinc_backfilled                                                          AS ntprobnp_loinc_backfilled,
        hours_since_admission                                                        AS ntprobnp_hours_since_adm,
        collected_at_utc                                                             AS ntprobnp_collected_utc,
        COUNT(*) OVER (PARTITION BY stay_id)                                         AS n_ntprobnp_in_stay,
        ROW_NUMBER() OVER (PARTITION BY stay_id ORDER BY collected_at_utc ASC,  lab_result_id::text ASC)  AS rn_first,
        ROW_NUMBER() OVER (PARTITION BY stay_id ORDER BY collected_at_utc DESC, lab_result_id::text DESC) AS rn_last
    FROM silver.fact_lab_result
    WHERE stay_id IS NOT NULL
      AND canonical_analyte = 'NT-proBNP'
      AND value_std IS NOT NULL
),
ntprobnp_per_stay AS (
    SELECT
        f.stay_id,
        f.n_ntprobnp_in_stay,
        f.ntprobnp_val                                                               AS adm_ntprobnp_pg_ml,
        f.ntprobnp_censored                                                          AS adm_ntprobnp_is_censored,
        f.ntprobnp_censor_op                                                         AS adm_ntprobnp_censor_op,
        f.ntprobnp_sending_lab                                                       AS adm_ntprobnp_lab,
        f.ntprobnp_loinc_backfilled                                                  AS adm_ntprobnp_loinc_backfilled,
        f.ntprobnp_hours_since_adm                                                   AS adm_ntprobnp_hours_since_adm,
        l.ntprobnp_val                                                               AS last_ntprobnp_pg_ml,
        l.ntprobnp_hours_since_adm                                                   AS last_ntprobnp_hours_since_adm
    FROM ntprobnp_ranked f
    JOIN ntprobnp_ranked l ON f.stay_id = l.stay_id AND l.rn_last = 1
    WHERE f.rn_first = 1
),
other_adm_labs_ranked AS (
    -- Earliest measurement per stay for key clinical confounders & biomarkers:
    -- Creatinine (already harmonized to mg/dL!), Sodium, Potassium, Hemoglobin, CRP, Troponin T hs.
    SELECT
        stay_id,
        canonical_analyte,
        value_std,
        is_censored,
        hours_since_admission,
        ROW_NUMBER() OVER (
            PARTITION BY stay_id, canonical_analyte
            ORDER BY collected_at_utc ASC, lab_result_id::text ASC
        ) AS rn
    FROM silver.fact_lab_result
    WHERE stay_id IS NOT NULL
      AND canonical_analyte IN ('Creatinine', 'Sodium', 'Potassium', 'Hemoglobin', 'CRP', 'Troponin T hs')
      AND value_std IS NOT NULL
),
other_adm_labs_pivoted AS (
    -- Pivot earliest confounder labs from long -> wide (1 row per stay_id) using FILTER
    SELECT
        stay_id,
        MAX(value_std) FILTER (WHERE canonical_analyte = 'Creatinine')               AS adm_creatinine_mg_dl,
        MAX(hours_since_admission) FILTER (WHERE canonical_analyte = 'Creatinine')   AS adm_creatinine_hours,
        MAX(value_std) FILTER (WHERE canonical_analyte = 'Sodium')                   AS adm_sodium_mmol_l,
        MAX(value_std) FILTER (WHERE canonical_analyte = 'Potassium')                AS adm_potassium_mmol_l,
        MAX(value_std) FILTER (WHERE canonical_analyte = 'Hemoglobin')               AS adm_hemoglobin_g_dl,
        MAX(value_std) FILTER (WHERE canonical_analyte = 'CRP')                      AS adm_crp_mg_l,
        MAX(value_std) FILTER (WHERE canonical_analyte = 'Troponin T hs')            AS adm_troponin_ng_l
    FROM other_adm_labs_ranked
    WHERE rn = 1
    GROUP BY stay_id
),
adm_vitals_ranked AS (
    -- Earliest cleaned active vital signs per stay (uses clean_numeric_value from silver.fact_vital,
    -- which already fixed gram-weights, decimal-shifted temps, and excluded zero pulses).
    SELECT
        stay_id,
        parameter_name,
        clean_numeric_value,
        ROW_NUMBER() OVER (
            PARTITION BY stay_id, parameter_name
            ORDER BY measured_at_utc ASC, obs_value_id::text ASC
        ) AS rn
    FROM silver.fact_vital
    WHERE stay_id IS NOT NULL
      AND clean_numeric_value IS NOT NULL
      AND parameter_name IN ('Systolisch', 'Diastolisch', 'Puls', 'Sauerstoffsättigung', 'Körpergewicht')
),
adm_vitals_pivoted AS (
    SELECT
        stay_id,
        MAX(clean_numeric_value) FILTER (WHERE parameter_name = 'Systolisch')           AS adm_sbp_mmhg,
        MAX(clean_numeric_value) FILTER (WHERE parameter_name = 'Diastolisch')          AS adm_dbp_mmhg,
        MAX(clean_numeric_value) FILTER (WHERE parameter_name = 'Puls')                 AS adm_hr_bpm,
        MAX(clean_numeric_value) FILTER (WHERE parameter_name = 'Sauerstoffsättigung')  AS adm_spo2_pct,
        MAX(clean_numeric_value) FILTER (WHERE parameter_name = 'Körpergewicht')        AS adm_weight_kg
    FROM adm_vitals_ranked
    WHERE rn = 1
    GROUP BY stay_id
),
stay_drg_context AS (
    -- Optional DRG severity context (safe 1:1 join because we filter NOT is_cancelled_case)
    SELECT
        b.stay_id,
        b.finance_case_id,
        b.is_fallzusammenfuehrung,
        fc.drg_code,
        fc.effective_weight
    FROM silver.bridge_stay_finance_case b
    JOIN silver.fact_finance_case fc ON b.finance_case_id = fc.finance_case_id
    WHERE NOT b.is_cancelled_case
)
SELECT
    -- 1. Identifiers & Hospital Context
    s.stay_id,
    s.master_person_id,
    rm.hf_stay_seq_num,
    (rm.hf_stay_seq_num = 1)                                                         AS is_index_hf_stay,
    s.clinic_name,
    s.clinic_short_name,
    s.discharge_dept_name,
    s.admission_cause,
    (s.admission_cause = 'N')                                                        AS is_emergency_admission,
    s.admitted_at_local,
    s.discharged_at_local,
    s.discharge_month,
    -- 2. Demographics & DQ Flags
    dp.sex_label,
    s.age_at_admission,
    dp.dq_implausible_age,                                                           -- True for the 8 persons >110 yrs
    -- 3. Heart Failure Diagnosis Classification
    hf.has_clinical_hf,
    hf.has_finance_hf,
    hf.clinical_hf_diag_type,
    hf.finance_hf_diag_type,
    hf.hf_diag_type,                                                                 -- 'HD' (primary) vs 'ND' (secondary)
    (hf.hf_diag_type = 'HD')                                                         AS is_primary_hf_hd,
    hf.hf_icd_code,
    hf.nyha_label,
    (hf.hf_icd_code = 'I50.14')                                                      AS is_nyha_iv,
    -- 4. Comorbidities
    COALESCE(cm.n_other_confirmed_icds, 0)::int                                      AS n_other_confirmed_icds,
    COALESCE(cm.comorb_afib, false)                                                  AS comorb_afib,
    COALESCE(cm.comorb_cad, false)                                                   AS comorb_cad,
    COALESCE(cm.comorb_hypertension, false)                                          AS comorb_hypertension,
    COALESCE(cm.comorb_diabetes, false)                                              AS comorb_diabetes,
    COALESCE(cm.comorb_ckd, false)                                                   AS comorb_ckd,
    COALESCE(cm.comorb_copd, false)                                                  AS comorb_copd,
    -- 5. Primary Exposure: Admission NT-proBNP (plus serial count & last value)
    COALESCE(np.n_ntprobnp_in_stay, 0)::int                                          AS n_ntprobnp_in_stay,
    np.adm_ntprobnp_pg_ml,
    COALESCE(np.adm_ntprobnp_is_censored, false)                                     AS adm_ntprobnp_is_censored,
    np.adm_ntprobnp_censor_op,
    np.adm_ntprobnp_lab,
    COALESCE(np.adm_ntprobnp_loinc_backfilled, false)                                AS adm_ntprobnp_loinc_backfilled,
    np.adm_ntprobnp_hours_since_adm,
    np.last_ntprobnp_pg_ml,
    np.last_ntprobnp_hours_since_adm,
    -- 6. Confounder Labs & Admission Vitals
    ol.adm_creatinine_mg_dl,
    ol.adm_creatinine_hours,
    ol.adm_sodium_mmol_l,
    ol.adm_potassium_mmol_l,
    ol.adm_hemoglobin_g_dl,
    ol.adm_crp_mg_l,
    ol.adm_troponin_ng_l,
    av.adm_sbp_mmhg,
    av.adm_dbp_mmhg,
    av.adm_hr_bpm,
    av.adm_spo2_pct,
    av.adm_weight_kg,
    -- 7. Billing / FZF Context (for transparency)
    dc.finance_case_id,
    COALESCE(dc.is_fallzusammenfuehrung, false)                                      AS is_fallzusammenfuehrung,
    dc.drg_code,
    dc.effective_weight,
    -- 8. Outcomes: Length of Stay & 30-Day Readmission (+ competing risk / censoring flags)
    s.los_hours::double precision                                                    AS los_hours,
    ROUND((s.los_hours / 24.0)::numeric, 2)::double precision                        AS los_days_exact,
    s.los_calendar_days,
    s.discharge_reason,
    s.is_in_hospital_death,
    s.is_right_censored_30d,
    rm.is_eligible_30d_readmission,
    rm.days_to_next_inpatient_adm,
    rm.is_readmitted_30d_all_cause,
    rm.is_readmitted_30d_hf
FROM silver.fact_stay s
JOIN hf_diag_per_stay hf           ON s.stay_id          = hf.stay_id
JOIN silver.dim_person dp          ON s.master_person_id = dp.master_person_id
JOIN readmission_metrics rm        ON s.stay_id          = rm.stay_id
LEFT JOIN comorbidities_per_stay cm ON s.stay_id         = cm.stay_id
LEFT JOIN ntprobnp_per_stay np     ON s.stay_id          = np.stay_id
LEFT JOIN other_adm_labs_pivoted ol ON s.stay_id         = ol.stay_id
LEFT JOIN adm_vitals_pivoted av    ON s.stay_id          = av.stay_id
LEFT JOIN stay_drg_context dc      ON s.stay_id          = dc.stay_id
WHERE s.is_completed_inpatient;                  -- stay_type = 1 AND status IN (4, 5)

ALTER TABLE gold.fact_hf_research_cohort ADD PRIMARY KEY (stay_id);


-- %% inspect_hf_cohort_overview
-- CHECK 1: High-level CONSORT counts split by HD (primary HF) vs ND (secondary HF).
-- Also confirms clinical vs. finance_coded HD/ND agreement and counts deaths/censoring/age DQ.
SELECT
    hf_diag_type,
    COUNT(*)                                                                         AS n_stays,
    COUNT(DISTINCT master_person_id)                                                 AS n_unique_patients,
    COUNT(*) FILTER (WHERE has_clinical_hf AND has_finance_hf)                       AS in_both_clinical_and_finance,
    COUNT(*) FILTER (WHERE clinical_hf_diag_type IS DISTINCT FROM finance_hf_diag_type) AS hd_nd_disagreement,
    COUNT(*) FILTER (WHERE is_nyha_iv)                                               AS n_nyha_iv,
    COUNT(*) FILTER (WHERE adm_ntprobnp_pg_ml IS NOT NULL)                           AS has_any_ntprobnp,
    COUNT(*) FILTER (WHERE adm_creatinine_mg_dl IS NOT NULL)                         AS has_creatinine,
    COUNT(*) FILTER (WHERE is_in_hospital_death)                                     AS n_in_hosp_deaths,
    COUNT(*) FILTER (WHERE is_right_censored_30d AND NOT is_in_hospital_death)       AS n_right_censored_30d,
    COUNT(*) FILTER (WHERE is_eligible_30d_readmission)                              AS n_eligible_30d_readm,
    COUNT(*) FILTER (WHERE dq_implausible_age)                                       AS n_implausible_age_gt110
FROM gold.fact_hf_research_cohort
GROUP BY hf_diag_type
ORDER BY hf_diag_type;


-- %% inspect_ntprobnp_timing_and_coverage
-- CHECK 2: Inspect the exact timing (`adm_ntprobnp_hours_since_adm`) and sending lab of
--          the earliest NT-proBNP per HF stay so we choose our admission window empirically.
SELECT
    hf_diag_type,
    CASE
        WHEN adm_ntprobnp_pg_ml IS NULL           THEN '0_missing_ntprobnp'
        WHEN adm_ntprobnp_hours_since_adm < 0     THEN '1_before_adm (<0h)'
        WHEN adm_ntprobnp_hours_since_adm <= 24   THEN '2_within_24h (0-24h)'
        WHEN adm_ntprobnp_hours_since_adm <= 48   THEN '3_24_to_48h'
        ELSE '4_after_48h (>48h)'
    END                                                                              AS timing_bucket,
    COUNT(*)                                                                         AS n_stays,
    COUNT(*) FILTER (WHERE adm_ntprobnp_lab = 'MVZ Labor Hafen')                     AS from_hafen_lab,
    COUNT(*) FILTER (WHERE adm_ntprobnp_is_censored)                                 AS n_censored_gt35000,
    ROUND(MIN(adm_ntprobnp_hours_since_adm)::numeric, 1)                             AS min_hrs,
    ROUND(MAX(adm_ntprobnp_hours_since_adm)::numeric, 1)                             AS max_hrs,
    ROUND(PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY adm_ntprobnp_pg_ml)::numeric, 1) AS median_ntprobnp
FROM gold.fact_hf_research_cohort
GROUP BY 1, 2
ORDER BY 1, 2;


-- %% inspect_readmission_and_comorbidities
-- CHECK 3: Verify 30-day readmission event counts (need sufficient events for logistic regression!),
--          check for any negative gap between stays, and inspect comorbidity & lab completeness.
SELECT
    hf_diag_type,
    COUNT(*) FILTER (WHERE is_eligible_30d_readmission AND adm_ntprobnp_pg_ml IS NOT NULL) AS n_elig_with_bnp,
    COUNT(*) FILTER (WHERE is_readmitted_30d_all_cause AND adm_ntprobnp_pg_ml IS NOT NULL) AS n_readm_30d_all_with_bnp,
    COUNT(*) FILTER (WHERE is_readmitted_30d_hf        AND adm_ntprobnp_pg_ml IS NOT NULL) AS n_readm_30d_hf_with_bnp,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE is_readmitted_30d_all_cause AND adm_ntprobnp_pg_ml IS NOT NULL)
        / NULLIF(COUNT(*) FILTER (WHERE is_eligible_30d_readmission AND adm_ntprobnp_pg_ml IS NOT NULL), 0),
        1
    )                                                                                AS readm_30d_all_pct,
    COUNT(*) FILTER (WHERE days_to_next_inpatient_adm < 0)                           AS negative_readm_gaps,
    COUNT(*) FILTER (WHERE is_fallzusammenfuehrung)                                  AS n_fzf_stays,
    COUNT(*) FILTER (WHERE n_ntprobnp_in_stay >= 2)                                  AS stays_with_serial_bnp,
    ROUND(100.0 * COUNT(*) FILTER (WHERE comorb_afib)         / NULLIF(COUNT(*), 0), 1) AS pct_afib,
    ROUND(100.0 * COUNT(*) FILTER (WHERE comorb_cad)          / NULLIF(COUNT(*), 0), 1) AS pct_cad,
    ROUND(100.0 * COUNT(*) FILTER (WHERE comorb_hypertension) / NULLIF(COUNT(*), 0), 1) AS pct_htn,
    ROUND(100.0 * COUNT(*) FILTER (WHERE comorb_diabetes)     / NULLIF(COUNT(*), 0), 1) AS pct_diabetes,
    ROUND(100.0 * COUNT(*) FILTER (WHERE comorb_ckd)          / NULLIF(COUNT(*), 0), 1) AS pct_ckd,
    ROUND(100.0 * COUNT(*) FILTER (WHERE comorb_copd)         / NULLIF(COUNT(*), 0), 1) AS pct_copd
FROM gold.fact_hf_research_cohort
GROUP BY hf_diag_type
ORDER BY hf_diag_type;
