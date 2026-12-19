
-- =====================================================================
-- FILE: sql/02_silver_clinical.sql
-- PHASE 2 (Part B): Clinical, Procedure, Vital & Lab Silver Tables
--
-- BUILDS 4 TABLES IN SCHEMA `silver`:
--   1. silver.fact_diagnosis   (active clinical + non-cancelled coded ICD-10-GM)
--   2. silver.fact_procedure   (non-cancelled coded OPS + linked OR surgery metadata)
--   3. silver.fact_vital       (ACTIVE vitals with unit/sensor fixes + DQ flags)
--   4. silver.fact_lab_result  (final non-superseded labs, unified analytes/units,
--                               preserved '>35000'/'<5' ceilings, linked to stay_id)
--
-- PREREQUISITE: sql/01_silver_core.sql must already have run.
-- IDEMPOTENT:   Every block drops and recreates its table cleanly.
-- =====================================================================
-- cell-188


-- %% build_fact_diagnosis
-- GRAIN: 1 row per (source_system, source_record_id, code_order).
--        - 'clinical'      : active clinical diagnoses (ICD-10-GM, code_system = 2)
--        - 'finance_coded' : billing diagnoses (HD/ND) on non-cancelled finance cases
-- PURPOSE:
--   1) Keep BOTH clinical and billing diagnoses in one clean table so Part 4 (HF Study)
--      and Part 5 (FHIR Condition) can compare or filter either source effortlessly.
--   2) Normalize the 6.5% malformed clinical ICD codes (e.g., 'I5013' -> 'I50.13',
--      'I50.13 G' -> 'I50.13') while keeping `icd_code_raw` + `dq_icd_normalized` flag.
--   3) Standardize certainty codes across both sources to German §301 letters (G/V/A/Z).
--   4) Guarantee ZERO fan-out on Fallzusammenführung (FZF) cases via `case_primary_stay`.
DROP TABLE IF EXISTS silver.fact_diagnosis;

CREATE TABLE silver.fact_diagnosis AS
WITH icd_latest AS (
    -- Pick the latest catalogue description per ICD code (DISTINCT ON is PostgreSQL's
    -- clean equivalent of Pandas .sort_values(...).drop_duplicates('code'))
    SELECT DISTINCT ON (code)
        code,
        version AS catalog_version,
        description AS icd_description
    FROM bronze_finance.icd_catalog
    ORDER BY code, version DESC
),
case_primary_stay AS (
    -- Map each non-cancelled finance_case_id to exactly 1 stay_id (exact for 99.5% of cases;
    -- earliest stay chronologically for the 11 Fallzusammenführung cases).
    SELECT
        finance_case_id,
        stay_id,
        is_fallzusammenfuehrung
    FROM (
        SELECT
            b.finance_case_id,
            b.stay_id,
            b.is_fallzusammenfuehrung,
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
clinical_raw AS (
    -- Source A: Active clinical ICD-10-GM diagnoses from clinical_db
    SELECT
        'clinical'::text                        AS source_system,
        ce.id                                   AS source_record_id,
        cc.code_order::int                      AS code_order,
        pm.master_person_id,
        ce.stay_id,
        b.finance_case_id,                      -- Safe 1:1 join (verified 0 stays with >1 active case)
        COALESCE(b.is_fallzusammenfuehrung, false) AS is_fallzusammenfuehrung,
        cc.code                                 AS icd_code_raw,
        -- Step 1 of normalization: strip trailing whitespace + stray certainty/dagger suffix (' G',' V',' A',' Z')
        -- Step 2 of normalization: if 4-5 chars without a dot (e.g., 'I5013'), insert '.' after char 3 -> 'I50.13'
        REGEXP_REPLACE(
            REGEXP_REPLACE(TRIM(cc.code), '\s+[GVAZ+*!]$', ''),
            '^([A-Z][0-9]{2})([0-9A-Z]{1,2})$',
            '\1.\2'
        )                                       AS icd_code_clean,
        CASE WHEN ce.is_main THEN 'HD' ELSE 'ND' END AS diag_type,
        -- Translate clinical integer certainty (1..4) to standard §301 letters (A/V/G/Z)
        CASE cd.certainty
            WHEN 1 THEN 'A'                     -- ausgeschlossen (excluded)
            WHEN 2 THEN 'V'                     -- Verdacht (suspected)
            WHEN 3 THEN 'G'                     -- gesichert (confirmed)
            WHEN 4 THEN 'Z'                     -- Zustand nach (status post)
            ELSE NULL
        END                                     AS certainty_code,
        NULL::text                              AS localisation,
        cc.code_role                            AS clinical_code_role, -- 1=primary, 2=dagger, 3=asterisk, 4=additional
        ce.version_group_id,
        ce.recorded_at                          AS recorded_at_utc,
        ce.onset_date,
        cd.free_text
    FROM bronze_clinical.condition_entry ce
    JOIN silver.person_id_map pm            ON ce.person_id = pm.raw_person_id
    JOIN bronze_clinical.condition_detail cd ON ce.detail_id = cd.id
    JOIN bronze_clinical.condition_code cc  ON cd.id = cc.detail_id
    LEFT JOIN silver.bridge_stay_finance_case b
           ON ce.stay_id = b.stay_id AND NOT b.is_cancelled_case
    WHERE ce.version_status  = 0                -- 0 = ACTIVE version
      AND ce.revision_status = 1                -- 1 = ACTIVE revision
      AND NOT ce.is_deleted                     -- Exclude soft-deleted rows
      AND cc.code_system     = 2                -- 2 = ICD-10-GM (excludes Alpha-ID=1, Orpha=3)
),
finance_raw AS (
    -- Source B: Coded billing diagnoses (HD/ND) on non-cancelled finance cases
    SELECT
        'finance_coded'::text                   AS source_system,
        cd.id                                   AS source_record_id,
        1                                       AS code_order,
        fc.master_person_id,
        cps.stay_id,
        cd.finance_case_id,
        COALESCE(cps.is_fallzusammenfuehrung, false) AS is_fallzusammenfuehrung,
        cd.icd_code                             AS icd_code_raw,
        REGEXP_REPLACE(
            REGEXP_REPLACE(TRIM(cd.icd_code), '\s+[GVAZ+*!]$', ''),
            '^([A-Z][0-9]{2})([0-9A-Z]{1,2})$',
            '\1.\2'
        )                                       AS icd_code_clean,
        cd.diag_type,                           -- 'HD' Hauptdiagnose | 'ND' Nebendiagnose
        cd.certainty                            AS certainty_code, -- 'G', 'V', 'A', 'Z'
        cd.localisation,                        -- 'R', 'L', 'B'
        NULL::smallint                          AS clinical_code_role,
        cd.condition_group_id                   AS version_group_id,
        fc.created_at_utc                       AS recorded_at_utc,
        NULL::date                              AS onset_date,
        NULL::text                              AS free_text
    FROM bronze_finance.coded_diagnosis cd
    JOIN silver.fact_finance_case fc ON cd.finance_case_id = fc.finance_case_id
    LEFT JOIN case_primary_stay cps  ON cd.finance_case_id = cps.finance_case_id
    WHERE NOT fc.is_cancelled                   -- Exclude cancelled (Storno) billing cases
),
combined AS (
    SELECT * FROM clinical_raw
    UNION ALL
    SELECT * FROM finance_raw
)
SELECT
    c.source_system,
    c.source_record_id,
    c.code_order,
    c.master_person_id,
    c.stay_id,
    c.finance_case_id,
    c.is_fallzusammenfuehrung,
    c.icd_code_raw,
    c.icd_code_clean,
    -- Flag rows where normalization actually repaired a malformed raw code (e.g. I5013 / I50.13 G)
    (c.icd_code_clean <> c.icd_code_raw)        AS dq_icd_normalized,
    il.icd_description,
    c.diag_type,
    c.certainty_code,
    (c.certainty_code = 'G')                    AS is_confirmed,
    -- Convenient Heart Failure flag (ICD-10-GM I50.*) for Part 4 & Part 5
    (c.icd_code_clean LIKE 'I50%')              AS is_heart_failure_i50,
    c.localisation,
    c.clinical_code_role,
    c.version_group_id,
    c.recorded_at_utc,
    c.onset_date,
    c.free_text
FROM combined c
LEFT JOIN icd_latest il ON c.icd_code_clean = il.code;

ALTER TABLE silver.fact_diagnosis
    ADD PRIMARY KEY (source_system, source_record_id, code_order);


-- %% build_fact_procedure
-- GRAIN: 1 row per non-cancelled bronze_finance.coded_procedure.id.
-- PURPOSE:
--   1) Provide all billed OPS procedures (ready for FHIR Procedure in Part 5).
--   2) Enrich surgical procedures with OR metadata from bronze_clinical.surgery.
--   3) Reconcile the flipped laterality integer schemes between microservices:
--        - finance_db.coded_procedure.laterality : 1 = RIGHT, 2 = LEFT, 3 = both
--        - clinical_db.surgery.laterality        : 1 = LEFT,  2 = RIGHT, 3 = both
--      and compute `dq_laterality_mismatch` to prove alignment.
DROP TABLE IF EXISTS silver.fact_procedure;

CREATE TABLE silver.fact_procedure AS
WITH ops_latest AS (
    SELECT DISTINCT ON (code)
        code,
        version AS catalog_version,
        description AS ops_description
    FROM bronze_finance.ops_catalog
    ORDER BY code, version DESC
),
case_primary_stay AS (
    SELECT finance_case_id, stay_id
    FROM (
        SELECT
            b.finance_case_id,
            b.stay_id,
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
enriched AS (
    SELECT
        cp.id                                   AS procedure_id,
        fc.master_person_id,
        -- Prefer explicit stay_id on coded_procedure, then linked surgery, then case primary stay
        COALESCE(cp.stay_id, s.stay_id, cps.stay_id) AS stay_id,
        cp.finance_case_id,
        cp.surgery_id,
        TRIM(cp.ops_code)                       AS ops_code,
        cp.ops_version,
        ol.ops_description,
        cp.is_primary,
        cp.performed_at                         AS performed_at_utc,
        -- Normalize coded_procedure laterality (1=RIGHT, 2=LEFT, 3=both)
        CASE cp.laterality
            WHEN 1 THEN 'right'
            WHEN 2 THEN 'left'
            WHEN 3 THEN 'both'
            ELSE NULL
        END                                     AS laterality_label,
        -- Normalize clinical surgery laterality (1=LEFT, 2=RIGHT, 3=both) for cross-check
        CASE s.laterality
            WHEN 1 THEN 'left'
            WHEN 2 THEN 'right'
            WHEN 3 THEN 'both'
            ELSE NULL
        END                                     AS surgery_laterality_label,
        -- Optional OR surgery details (NULL for non-OR procedures like bedside echo / catheter)
        sc.name                                 AS surgery_class_name,
        s.status                                AS surgery_status,
        s.operating_room,
        s.urgency                               AS surgery_urgency,
        s.start_documented                      AS surgery_start_documented,
        s.start_time                            AS surgery_start_utc,
        s.end_time                              AS surgery_end_utc,
        CASE
            WHEN s.start_documented AND s.start_time IS NOT NULL AND s.end_time IS NOT NULL
            THEN ROUND((EXTRACT(EPOCH FROM (s.end_time - s.start_time)) / 60.0)::numeric, 1)
        END                                     AS surgery_duration_min
    FROM bronze_finance.coded_procedure cp
    JOIN silver.fact_finance_case fc         ON cp.finance_case_id = fc.finance_case_id
    LEFT JOIN bronze_clinical.surgery s      ON cp.surgery_id      = s.id
    LEFT JOIN bronze_clinical.surgery_class sc ON s.surgery_class_id = sc.id
    LEFT JOIN ops_latest ol                  ON TRIM(cp.ops_code)  = ol.code
    LEFT JOIN case_primary_stay cps          ON cp.finance_case_id = cps.finance_case_id
    WHERE NOT fc.is_cancelled                -- Exclude procedures on cancelled (Storno) cases
)
SELECT
    e.*,
    -- True only if a linked surgery disagrees with coded_procedure AFTER flipping 1/2
    (e.surgery_id IS NOT NULL AND e.laterality_label IS DISTINCT FROM e.surgery_laterality_label)
        AS dq_laterality_mismatch
FROM enriched e;

ALTER TABLE silver.fact_procedure ADD PRIMARY KEY (procedure_id);


-- %% build_fact_vital
-- GRAIN: 1 row per ACTIVE vital-sign row (bronze_observation.obs_value where status = 2).
-- PURPOSE:
--   1) Filter strictly to status = 2 (ACTIVE in observation_db; note flipped vs clinical_db!).
--   2) Resolve all 1,119 stale pre-merge person_ids via silver.person_id_map.
--   3) Apply audited unit/sensor repairs while preserving raw values + transparent `dq_vital_flag`:
--        - Weight > 50,000 kg (12 rows)  -> divide by 1000 ('unit_grams_to_kg')
--        - Temp 3.0..4.5 °C   (39 rows)  -> multiply by 10 ('decimal_shift_x10')
--        - Pulse = 0 /min     (20 rows)  -> set clean value NULL ('excluded_zero_pulse')
--        - Weight 25..30 kg   (7 rows)   -> KEPT AS-IS (pediatric patients aged >= 12)
--   4) Validate LOINC syntax (`^[0-9]+-[0-9]$`) so pseudo-code 'VEIOS-NRS-01' is never
--      emitted as an official LOINC code during Part 5 FHIR R4 export.
DROP TABLE IF EXISTS silver.fact_vital;

CREATE TABLE silver.fact_vital AS
WITH base_vitals AS (
    SELECT
        v.id                                    AS obs_value_id,
        v.revision_group_id,
        pm.master_person_id,
        v.stay_id,
        v.parameter_id,
        v.parent_value_id,                      -- Links Systolic/Diastolic rows to parent Blood Pressure row
        p.name                                  AS parameter_name,
        p.loinc_code                            AS raw_loinc_code,
        -- Keep only syntactically valid LOINC codes (drops 'VEIOS-NRS-01' pseudo-code)
        CASE
            WHEN p.loinc_code ~ '^[0-9]+-[0-9]$' THEN p.loinc_code
            ELSE NULL
        END                                     AS valid_loinc_code,
        p.value_type,                           -- 0=group, 1=int, 2=bool, 3=decimal, 4=text
        p.default_unit                          AS unit_text,
        -- Standard UCUM unit code for FHIR Observation export (Part 5)
        CASE p.default_unit
            WHEN 'mmHg' THEN 'mm[Hg]'
            WHEN '/min' THEN '/min'
            WHEN '°C'   THEN 'Cel'
            WHEN 'kg'   THEN 'kg'
            WHEN 'cm'   THEN 'cm'
            WHEN '%'    THEN '%'
            ELSE NULL
        END                                     AS ucum_code,
        -- Unify integer and decimal measurements into one raw numeric column
        COALESCE(v.num_value, v.int_value::double precision) AS raw_numeric_value,
        v.bool_value,
        v.text_value,
        v.measured_at                           AS measured_at_utc,
        v.source                                AS source_code,
        CASE v.source
            WHEN 1 THEN 'manual'
            WHEN 2 THEN 'device'
            ELSE 'unknown'
        END                                     AS source_label
    FROM bronze_observation.obs_value v
    JOIN bronze_observation.obs_parameter p ON v.parameter_id = p.id
    JOIN silver.person_id_map pm            ON v.person_id    = pm.raw_person_id
    WHERE v.status = 2                      -- 2 = ACTIVE (excludes 1=EDITABLE and 3=DISABLED)
)
SELECT
    bv.*,
    -- Apply targeted, clinically justified DQ fixes
    CASE
        WHEN bv.parameter_name = 'Körpergewicht' AND bv.raw_numeric_value > 50000
            THEN ROUND((bv.raw_numeric_value / 1000.0)::numeric, 2)::double precision
        WHEN bv.parameter_name = 'Temperatur'    AND bv.raw_numeric_value BETWEEN 3.0 AND 4.5
            THEN ROUND((bv.raw_numeric_value * 10.0)::numeric, 1)::double precision
        WHEN bv.parameter_name = 'Puls'          AND bv.raw_numeric_value = 0
            THEN NULL
        ELSE bv.raw_numeric_value
    END                                         AS clean_numeric_value,
    CASE
        WHEN bv.parameter_name = 'Körpergewicht' AND bv.raw_numeric_value > 50000
            THEN 'unit_grams_to_kg'
        WHEN bv.parameter_name = 'Temperatur'    AND bv.raw_numeric_value BETWEEN 3.0 AND 4.5
            THEN 'decimal_shift_x10'
        WHEN bv.parameter_name = 'Puls'          AND bv.raw_numeric_value = 0
            THEN 'excluded_zero_pulse'
        ELSE 'ok'
    END                                         AS dq_vital_flag
FROM base_vitals bv;

ALTER TABLE silver.fact_vital ADD PRIMARY KEY (obs_value_id);


-- %% build_fact_lab_result
-- GRAIN: 1 row per final, non-superseded lab_result.id
--        (NOT lr.superseded AND lr.status = 2 AND lrp.status = 2).
-- PURPOSE:
--   1) Filtering out superseded/preliminary/cancelled rows eliminates 100% of extreme
--      10x HL7 lab transmission outliers (verified dd_lab_outliers = 0).
--   2) Unify the 3 split analytes from MVZ Labor Hafen (missing LOINC codes):
--        - NT-pro BNP (PROBNP, NULL)  -> NT-proBNP  (LOINC 33762-6, pg/mL)
--        - Kreatinin (enzym.) (µmol/l)-> Creatinine (LOINC 2160-0,  mg/dL, value / 88.4)
--        - CRP (mg/dl)                -> CRP        (LOINC 1988-5,  mg/L,  value * 10.0)
--   3) Preserve censored text values ('>35000' NT-proBNP, '<5' CRP) by extracting the
--      numeric threshold + explicit `censor_operator` ('>' / '<') + `is_censored` flag!
--   4) Convert naive local `collected_at` (Europe/Berlin) to UTC (`collected_at_utc`)
--      so all turnaround times and stay admission windows are exact (0 negative intervals).
--   5) Bridge the missing lab -> stay key: labs only have `finance_case_id`, so we resolve
--      every lab report to its exact physical `stay_id` (1:1 for single-stay cases, or
--      timestamp-window match for the 11 Fallzusammenführung cases).
DROP TABLE IF EXISTS silver.fact_lab_result;

CREATE TABLE silver.fact_lab_result AS
WITH report_stay_ranked AS (
    -- Resolve each lab_report.id -> exact stay_id via silver.bridge_stay_finance_case
    SELECT
        lrp.id AS report_id,
        b.stay_id,
        b.n_stays_in_case,
        CASE
            WHEN b.n_stays_in_case = 1 THEN 'unique_case_stay'
            WHEN (lrp.collected_at AT TIME ZONE 'Europe/Berlin')
                 BETWEEN (s.admitted_at_utc - INTERVAL '24 hours')
                     AND COALESCE(s.discharged_at_utc + INTERVAL '24 hours', TIMESTAMPTZ '2026-10-01 06:00:00+02')
                 THEN 'fzf_time_window'
            ELSE 'fzf_nearest_stay'
        END AS stay_link_method,
        ROW_NUMBER() OVER (
            PARTITION BY lrp.id
            ORDER BY
                -- Priority 1: unique 1:1 case, Priority 2: inside [adm-24h, dis+24h], Priority 3: nearest stay
                CASE
                    WHEN b.n_stays_in_case = 1 THEN 1
                    WHEN (lrp.collected_at AT TIME ZONE 'Europe/Berlin')
                         BETWEEN (s.admitted_at_utc - INTERVAL '24 hours')
                             AND COALESCE(s.discharged_at_utc + INTERVAL '24 hours', TIMESTAMPTZ '2026-10-01 06:00:00+02')
                         THEN 2
                    ELSE 3
                END ASC,
                -- Tie-breaker: shortest distance in seconds to the stay interval [admitted, discharged]
                CASE
                    WHEN (lrp.collected_at AT TIME ZONE 'Europe/Berlin') < s.admitted_at_utc
                        THEN EXTRACT(EPOCH FROM (s.admitted_at_utc - (lrp.collected_at AT TIME ZONE 'Europe/Berlin')))
                    WHEN s.discharged_at_utc IS NOT NULL
                         AND (lrp.collected_at AT TIME ZONE 'Europe/Berlin') > s.discharged_at_utc
                        THEN EXTRACT(EPOCH FROM ((lrp.collected_at AT TIME ZONE 'Europe/Berlin') - s.discharged_at_utc))
                    ELSE 0
                END ASC,
                s.admitted_at_utc ASC
        ) AS rn
    FROM bronze_observation.lab_report lrp
    JOIN silver.bridge_stay_finance_case b
      ON lrp.finance_case_id = b.finance_case_id
     AND NOT b.is_cancelled_case
    JOIN silver.fact_stay s
      ON b.stay_id = s.stay_id
    WHERE lrp.status = 2
),
report_stay_best AS (
    SELECT report_id, stay_id, stay_link_method
    FROM report_stay_ranked
    WHERE rn = 1
),
parsed_labs AS (
    SELECT
        lr.id                                   AS lab_result_id,
        lr.group_id                             AS lab_group_id,
        lrp.id                                  AS lab_report_id,
        pm.master_person_id,
        lrp.finance_case_id,
        rsb.stay_id,
        COALESCE(rsb.stay_link_method, 'unlinked') AS stay_link_method,
        lrp.sending_lab,
        lrp.order_number,
        lp.panel_name,
        a.id                                    AS raw_analyte_id,
        a.short_key                             AS raw_short_key,
        a.name                                  AS raw_analyte_name,
        a.loinc_code                            AS raw_loinc_code,
        -- Canonical harmonized analyte name across both lab systems
        CASE
            WHEN a.short_key IN ('NTBNP', 'PROBNP') THEN 'NT-proBNP'
            WHEN a.short_key = 'KREA'               THEN 'Creatinine'
            WHEN a.short_key = 'CRP'                THEN 'CRP'
            WHEN a.short_key = 'GLU'                THEN 'Glucose'
            WHEN a.short_key = 'HB'                 THEN 'Hemoglobin'
            WHEN a.short_key = 'HBA1C'              THEN 'HbA1c'
            WHEN a.short_key = 'K'                  THEN 'Potassium'
            WHEN a.short_key = 'NA'                 THEN 'Sodium'
            WHEN a.short_key = 'LEUK'               THEN 'Leukocytes'
            WHEN a.short_key = 'THRO'               THEN 'Platelets'
            WHEN a.short_key = 'TNTHS'              THEN 'Troponin T hs'
            ELSE a.name
        END                                     AS canonical_analyte,
        -- Canonical LOINC code (repairs the 3 missing LOINCs from MVZ Labor Hafen)
        CASE
            WHEN a.short_key IN ('NTBNP', 'PROBNP') THEN '33762-6'
            WHEN a.short_key = 'KREA'               THEN '2160-0'
            WHEN a.short_key = 'CRP'                THEN '1988-5'
            ELSE a.loinc_code
        END                                     AS canonical_loinc,
        -- Raw measurements & censor detection ('>35000', '<5')
        lr.numeric_value::double precision      AS raw_numeric_value,
        lr.text_value                           AS raw_text_value,
        lr.unit_text                            AS raw_unit_text,
        CASE
            WHEN lr.numeric_value IS NULL AND lr.text_value ~ '^\s*>' THEN '>'
            WHEN lr.numeric_value IS NULL AND lr.text_value ~ '^\s*<' THEN '<'
            ELSE NULL
        END                                     AS censor_operator,
        -- Parse numeric bound from text_value when numeric_value is NULL (handles ',' or '.')
        COALESCE(
            lr.numeric_value::double precision,
            NULLIF(REGEXP_REPLACE(REPLACE(lr.text_value, ',', '.'), '[^0-9\.]', '', 'g'), '')::double precision
        )                                       AS parsed_raw_value,
        lr.reference_range,
        lr.abnormal_flag,
        -- Timestamps: normalize local Berlin collected_at -> UTC
        lrp.collected_at                        AS collected_at_local,
        (lrp.collected_at AT TIME ZONE 'Europe/Berlin') AS collected_at_utc,
        lrp.received_at                         AS received_at_utc,
        lr.observed_at                          AS observed_at_utc
    FROM bronze_observation.lab_result lr
    JOIN bronze_observation.analyte a       ON lr.analyte_id = a.id
    JOIN bronze_observation.lab_panel lp    ON lr.panel_id   = lp.id
    JOIN bronze_observation.lab_report lrp  ON lp.report_id  = lrp.id
    JOIN silver.person_id_map pm            ON lrp.person_id = pm.raw_person_id
    LEFT JOIN report_stay_best rsb          ON lrp.id        = rsb.report_id
    WHERE NOT lr.superseded                 -- Exclude corrected-away rows (88 rows)
      AND lr.status  = 2                    -- 2 = final result (excludes prelim/withdrawn)
      AND lrp.status = 2                    -- 2 = final report (excludes prelim/cancelled)
)
SELECT
    pl.lab_result_id,
    pl.lab_group_id,
    pl.lab_report_id,
    pl.master_person_id,
    pl.finance_case_id,
    pl.stay_id,
    pl.stay_link_method,
    pl.sending_lab,
    pl.order_number,
    pl.panel_name,
    pl.canonical_analyte,
    pl.canonical_loinc,
    pl.raw_short_key,
    pl.raw_analyte_name,
    pl.raw_loinc_code,
    -- Flag whether LOINC was missing from the lab feed and backfilled by our harmonization rule
    (pl.raw_loinc_code IS NULL AND pl.canonical_loinc IS NOT NULL) AS dq_loinc_backfilled,
    pl.raw_numeric_value,
    pl.raw_text_value,
    pl.raw_unit_text,
    pl.censor_operator,
    (pl.censor_operator IS NOT NULL)        AS is_censored,
    -- Unit-standardized numeric value (converts Creatinine µmol/L -> mg/dL and CRP mg/dL -> mg/L)
    CASE
        WHEN pl.canonical_analyte = 'Creatinine' AND LOWER(pl.raw_unit_text) IN ('µmol/l', 'umol/l')
            THEN ROUND((pl.parsed_raw_value / 88.4)::numeric, 3)::double precision
        WHEN pl.canonical_analyte = 'CRP'        AND LOWER(pl.raw_unit_text) = 'mg/dl'
            THEN ROUND((pl.parsed_raw_value * 10.0)::numeric, 3)::double precision
        ELSE pl.parsed_raw_value
    END                                     AS value_std,
    -- Standardized human-readable unit
    CASE pl.canonical_analyte
        WHEN 'Creatinine'    THEN 'mg/dL'
        WHEN 'CRP'           THEN 'mg/L'
        WHEN 'NT-proBNP'     THEN 'pg/mL'
        WHEN 'Glucose'       THEN 'mg/dL'
        WHEN 'Hemoglobin'    THEN 'g/dL'
        WHEN 'HbA1c'         THEN '%'
        WHEN 'Potassium'     THEN 'mmol/L'
        WHEN 'Sodium'        THEN 'mmol/L'
        WHEN 'Leukocytes'    THEN '/nL'
        WHEN 'Platelets'     THEN '/nL'
        WHEN 'Troponin T hs' THEN 'ng/L'
        ELSE pl.raw_unit_text
    END                                     AS unit_std,
    -- Official UCUM unit code for FHIR R4 Observation export (Part 5)
    CASE pl.canonical_analyte
        WHEN 'Creatinine'    THEN 'mg/dL'
        WHEN 'CRP'           THEN 'mg/L'
        WHEN 'NT-proBNP'     THEN 'pg/mL'
        WHEN 'Glucose'       THEN 'mg/dL'
        WHEN 'Hemoglobin'    THEN 'g/dL'
        WHEN 'HbA1c'         THEN '%'
        WHEN 'Potassium'     THEN 'mmol/L'
        WHEN 'Sodium'        THEN 'mmol/L'
        WHEN 'Leukocytes'    THEN '10*3/uL'
        WHEN 'Platelets'     THEN '10*3/uL'
        WHEN 'Troponin T hs' THEN 'ng/L'
        ELSE pl.raw_unit_text
    END                                     AS ucum_code,
    -- Flag whether numeric scaling was applied during unit harmonization
    (
        (pl.canonical_analyte = 'Creatinine' AND LOWER(pl.raw_unit_text) IN ('µmol/l', 'umol/l'))
        OR (pl.canonical_analyte = 'CRP'     AND LOWER(pl.raw_unit_text) = 'mg/dl')
    )                                       AS dq_unit_converted,
    pl.reference_range,
    pl.abnormal_flag,
    pl.collected_at_local,
    pl.collected_at_utc,
    pl.received_at_utc,
    pl.observed_at_utc,
    -- Hours relative to stay admission (critical for Part 4 admission NT-proBNP window!)
    CASE
        WHEN s.admitted_at_utc IS NOT NULL AND pl.collected_at_utc IS NOT NULL
        THEN ROUND((EXTRACT(EPOCH FROM (pl.collected_at_utc - s.admitted_at_utc)) / 3600.0)::numeric, 2)
    END                                     AS hours_since_admission
FROM parsed_labs pl
LEFT JOIN silver.fact_stay s ON pl.stay_id = s.stay_id;

ALTER TABLE silver.fact_lab_result ADD PRIMARY KEY (lab_result_id);


-- %% verify_silver_clinical
-- Post-build verification scorecard for all 4 clinical Silver tables
SELECT 'silver.fact_diagnosis (by source_system)' AS check_name,
       STRING_AGG(source_system || '=' || cnt::text || ' (norm=' || norm_cnt::text || ')', ', ' ORDER BY source_system) AS result
FROM (
    SELECT source_system, COUNT(*) AS cnt, COUNT(*) FILTER (WHERE dq_icd_normalized) AS norm_cnt
    FROM silver.fact_diagnosis GROUP BY source_system
) a
UNION ALL
SELECT 'HF (I50% confirmed) counts: clinical vs finance_coded',
       STRING_AGG(source_system || '=' || cnt::text, ', ' ORDER BY source_system)
FROM (
    SELECT source_system, COUNT(*) AS cnt
    FROM silver.fact_diagnosis
    WHERE is_heart_failure_i50 AND is_confirmed
    GROUP BY source_system
) b
UNION ALL
SELECT 'silver.fact_procedure (total / linked_surgery / lat_mismatches)',
       COUNT(*)::text || ' / ' || COUNT(surgery_id)::text || ' / '
       || COUNT(*) FILTER (WHERE dq_laterality_mismatch)::text
FROM silver.fact_procedure
UNION ALL
SELECT 'silver.fact_vital (total active / DQ flags)',
       (SELECT COUNT(*)::text FROM silver.fact_vital) || ' | ' ||
       (SELECT STRING_AGG(dq_vital_flag || '=' || cnt::text, ', ' ORDER BY dq_vital_flag)
        FROM (SELECT dq_vital_flag, COUNT(*) AS cnt FROM silver.fact_vital GROUP BY dq_vital_flag) v)
UNION ALL
SELECT 'silver.fact_lab_result (total final / unit_converted / loinc_backfilled / censored)',
       COUNT(*)::text || ' / ' || COUNT(*) FILTER (WHERE dq_unit_converted)::text
       || ' / ' || COUNT(*) FILTER (WHERE dq_loinc_backfilled)::text
       || ' / ' || COUNT(*) FILTER (WHERE is_censored)::text
FROM silver.fact_lab_result
UNION ALL
SELECT 'silver.fact_lab_result stay_link_method breakdown',
       STRING_AGG(stay_link_method || '=' || cnt::text, ', ' ORDER BY stay_link_method)
FROM (SELECT stay_link_method, COUNT(*) AS cnt FROM silver.fact_lab_result GROUP BY stay_link_method) l
UNION ALL
SELECT 'NT-proBNP harmonized (total / Hafen backfilled / >35000 censored / min..max)',
       COUNT(*)::text || ' / ' || COUNT(*) FILTER (WHERE dq_loinc_backfilled)::text
       || ' / ' || COUNT(*) FILTER (WHERE is_censored)::text
       || ' / ' || ROUND(MIN(value_std)::numeric, 1)::text || '..' || ROUND(MAX(value_std)::numeric, 1)::text
FROM silver.fact_lab_result
WHERE canonical_analyte = 'NT-proBNP'
UNION ALL
SELECT 'Creatinine harmonized (total / converted from umol/L / min..max mg/dL)',
       COUNT(*)::text || ' / ' || COUNT(*) FILTER (WHERE dq_unit_converted)::text
       || ' / ' || ROUND(MIN(value_std)::numeric, 2)::text || '..' || ROUND(MAX(value_std)::numeric, 2)::text
FROM silver.fact_lab_result
WHERE canonical_analyte = 'Creatinine';
