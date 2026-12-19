-- =====================================================================
-- FILE: sql/01_silver_core.sql
-- PHASE 2 (Part A): Core Integrated Analytical Model (Case Part 1)

-- BUILDS 6 TABLES IN SCHEMA `silver`:
--   1. silver.person_id_map           (2,044 raw person_ids -> 1,985 master patients)
--   2. silver.dim_person              (1 row per unique master patient)
--   3. silver.dim_org_department      (1 row per Fachabteilung -> Division -> Haus + IK)
--   4. silver.fact_stay               (1 row per physical stay, UTC-aligned + dept)
--   5. silver.fact_finance_case       (1 row per billing case + current DRG + primary insurer)
--   6. silver.bridge_stay_finance_case (interface bridge + 89 recovered fallback links)
--
-- IDEMPOTENT: Every block drops and recreates its table cleanly so you can
--             re-run any block safely without side effects.
-- =====================================================================
-- cell-184

-- %% build_person_id_map
-- GRAIN: 1 row per raw bronze_registry.person.id (all 2,044 rows).
-- PURPOSE: Resolve BOTH:
--   1) 56 official registry merges (bronze_registry.person_merge; verified 0 chains)
--   2) 3 unmerged KVNR duplicate pairs found in our DQ audit (identical KVNR + DOB + sex,
--      differing only by a spelling typo / extra space in family_name).
-- RULE FOR KVNR DUPLICATES: Pick the surviving master_person_id deterministically by:
--   most stays first -> earliest created_at -> smallest UUID text.
DROP TABLE IF EXISTS silver.person_id_map;

CREATE TABLE silver.person_id_map AS
WITH step1_official_merge AS (
    -- Map every raw person_id through official person_merge (if merged away -> target_person_id)
    SELECT
        p.id                                    AS raw_person_id,
        COALESCE(pm.target_person_id, p.id)     AS after_official_id,
        (pm.source_person_id IS NOT NULL)       AS was_officially_merged
    FROM bronze_registry.person p
    LEFT JOIN bronze_registry.person_merge pm
           ON p.id = pm.source_person_id
),
active_stay_counts AS (
    -- Count stays per active person so we keep the richer record as master in KVNR duplicates
    SELECT person_id, COUNT(*) AS n_stays
    FROM bronze_registry.stay
    GROUP BY person_id
),
kvnr_ranked AS (
    -- Rank active non-merged persons sharing the exact same (KVNR, birth_date, sex)
    SELECT
        p.id AS person_id,
        pi.value AS kvnr,
        p.birth_date,
        p.sex,
        ROW_NUMBER() OVER (
            PARTITION BY pi.value, p.birth_date, p.sex
            ORDER BY COALESCE(sc.n_stays, 0) DESC, p.created_at ASC, p.id::text ASC
        ) AS rn
    FROM bronze_registry.person p
    JOIN bronze_registry.person_identifier pi
      ON p.id = pi.person_id AND pi.id_type = 1          -- 1 = KVNR (10-digit statutory health ID)
    LEFT JOIN active_stay_counts sc ON p.id = sc.person_id
    WHERE NOT p.is_merged
),
kvnr_dedup_map AS (
    -- Map duplicate rank > 1 rows to their rank = 1 master record
    SELECT
        dup.person_id    AS dup_person_id,
        master.person_id AS canonical_person_id
    FROM kvnr_ranked dup
    JOIN kvnr_ranked master
      ON dup.kvnr       = master.kvnr
     AND dup.birth_date = master.birth_date
     AND dup.sex        = master.sex
     AND master.rn      = 1
    WHERE dup.rn > 1
)
SELECT
    s1.raw_person_id,
    -- Final master ID: apply KVNR dedup on top of official registry merge
    COALESCE(kd.canonical_person_id, s1.after_official_id) AS master_person_id,
    CASE
        WHEN s1.was_officially_merged THEN 'registry_merge'
        WHEN kd.dup_person_id IS NOT NULL THEN 'kvnr_dedup'
        ELSE 'direct'
    END AS resolution_source
FROM step1_official_merge s1
LEFT JOIN kvnr_dedup_map kd
       ON s1.after_official_id = kd.dup_person_id;

ALTER TABLE silver.person_id_map ADD PRIMARY KEY (raw_person_id);


-- %% build_dim_person
-- GRAIN: 1 row per unique master_person_id (1,985 rows).
-- PURPOSE: Clean patient dimension with demographics, KVNR/MRN/PKV identifiers,
--          corrected mortality flag (reconciling the 3 stays with discharge_reason='079'
--          where person.is_deceased was still False), and DQ flag for age > 110.
DROP TABLE IF EXISTS silver.dim_person;

CREATE TABLE silver.dim_person AS
WITH master_ids AS (
    SELECT DISTINCT master_person_id
    FROM silver.person_id_map
),
in_hospital_deaths AS (
    -- Identify patients who died during a stay (discharge_reason='079') even if registry flag missed it
    SELECT
        pm.master_person_id,
        MIN(s.discharged_at) AS stay_death_at
    FROM bronze_registry.stay s
    JOIN silver.person_id_map pm ON s.person_id = pm.raw_person_id
    WHERE s.discharge_reason = '079'
    GROUP BY pm.master_person_id
),
ids_pivoted AS (
    -- Pivot person_identifier (1=KVNR, 2=MRN, 3=PKV) to 1 row per master_person_id
    -- MAX() picks the non-NULL value cleanly across any merged records
    SELECT
        pm.master_person_id,
        MAX(pi.value) FILTER (WHERE pi.id_type = 1) AS kvnr,
        MAX(pi.value) FILTER (WHERE pi.id_type = 2) AS mrn,
        MAX(pi.value) FILTER (WHERE pi.id_type = 3) AS pkv_number
    FROM bronze_registry.person_identifier pi
    JOIN silver.person_id_map pm ON pi.person_id = pm.raw_person_id
    GROUP BY pm.master_person_id
)
SELECT
    p.id                                                            AS master_person_id,
    -- Trim whitespace/double spaces in names for cleanliness (stripped later in FHIR FDZ export)
    TRIM(REGEXP_REPLACE(pn.given_name,  '\s+', ' ', 'g'))           AS given_name,
    TRIM(REGEXP_REPLACE(pn.family_name, '\s+', ' ', 'g'))           AS family_name,
    pn.birth_name,
    pn.academic_title,
    p.sex                                                           AS sex_code,
    CASE p.sex
        WHEN 1 THEN 'male'
        WHEN 2 THEN 'female'
        WHEN 3 THEN 'other'
        ELSE 'unknown'
    END                                                             AS sex_label,
    p.birth_date::date                                              AS birth_date,
    -- Age at dataset snapshot (2026-10-01) for quick profiling & DQ flagging
    EXTRACT(YEAR FROM AGE(DATE '2026-10-01', p.birth_date::date))::int AS age_at_snapshot,
    -- Flag the 8 patients with implausible ages (>110, up to 126) instead of silently dropping them
    (EXTRACT(YEAR FROM AGE(DATE '2026-10-01', p.birth_date::date)) > 110) AS dq_implausible_age,
    -- Reconcile registry mortality flag with in-hospital death discharge code ('079')
    (p.is_deceased OR ihd.master_person_id IS NOT NULL)             AS is_deceased,
    COALESCE(p.deceased_at, ihd.stay_death_at)                      AS deceased_at_local,
    (NOT p.is_deceased AND ihd.master_person_id IS NOT NULL)        AS dq_death_flag_reconciled,
    p.nationality_iso3,
    p.marital_status                                                AS marital_status_code,
    a.postal_code,
    a.city,
    a.country_iso3,
    ip.kvnr,
    ip.mrn,
    ip.pkv_number
FROM master_ids m
JOIN bronze_registry.person p              ON m.master_person_id = p.id
LEFT JOIN bronze_registry.person_name pn   ON p.name_id          = pn.id
LEFT JOIN bronze_registry.address a        ON p.address_id       = a.id
LEFT JOIN ids_pivoted ip                   ON p.id               = ip.master_person_id
LEFT JOIN in_hospital_deaths ihd           ON p.id               = ihd.master_person_id;

ALTER TABLE silver.dim_person ADD PRIMARY KEY (master_person_id);


-- %% build_dim_org_department
-- GRAIN: 1 row per Fachabteilung (org_unit where unit_type = 3).
-- PURPOSE: Flatten Department (3) -> Division (2) -> Clinic/Haus (1) and attach
--          Hospital IK (id_type=1) + §301 Fachabteilungsschlüssel (category_type=1).
-- WHY DEPARTMENT LEVEL (NOT WARD LEVEL):
--   Audit Section 2 proved 2 interdisciplinary wards (IMC KAH, IMC KNM) have 2 parent
--   departments. Joining stays via wards causes fan-out; stay_unit_movement directly
--   gives department_unit_id, so modeling at department grain avoids 100% of fan-out!
DROP TABLE IF EXISTS silver.dim_org_department;

CREATE TABLE silver.dim_org_department AS
SELECT
    dept.id                  AS department_unit_id,
    dept.name                AS department_name,
    dept.short_name          AS department_short_name,
    dept.is_deleted          AS department_is_deleted,
    cat.value                AS fachabteilung_code_301,     -- §301 SGB V 4-digit code (e.g., '0300')
    div.id                   AS division_unit_id,
    div.name                 AS division_name,
    clinic.id                AS clinic_unit_id,
    clinic.name              AS clinic_name,
    clinic.short_name        AS clinic_short_name,
    ext_ik.value             AS hospital_ik,                -- Hospital IK (joins finance_case.hospital_ik)
    ext_loc.value            AS hospital_locnr              -- Standortnummer (LOCNR)
FROM bronze_registry.org_unit dept
-- Direct parent of Department (type 3) is Division (type 2), or Clinic (type 1) if flat
LEFT JOIN bronze_registry.org_unit_parent p1 ON dept.id = p1.unit_id
LEFT JOIN bronze_registry.org_unit div       ON p1.parent_unit_id = div.id
-- Direct parent of Division (type 2) is Clinic/Haus (type 1)
LEFT JOIN bronze_registry.org_unit_parent p2 ON div.id = p2.unit_id
LEFT JOIN bronze_registry.org_unit clinic    ON COALESCE(p2.parent_unit_id, p1.parent_unit_id) = clinic.id
                                            AND clinic.unit_type = 1
LEFT JOIN bronze_registry.org_unit_category cat
       ON dept.id = cat.unit_id AND cat.category_type = 1
LEFT JOIN bronze_registry.org_unit_external_id ext_ik
       ON clinic.id = ext_ik.unit_id AND ext_ik.id_type = 1
LEFT JOIN bronze_registry.org_unit_external_id ext_loc
       ON clinic.id = ext_loc.unit_id AND ext_loc.id_type = 3
WHERE dept.unit_type = 3;

ALTER TABLE silver.dim_org_department ADD PRIMARY KEY (department_unit_id);


-- %% build_fact_stay
-- GRAIN: 1 row per physical stay (all 2,990 rows from bronze_registry.stay).
-- PURPOSE: Clinical "Fall" foundation used for Research (Part 4) and FHIR Encounter (Part 5).
-- KEY CLEANING RULES EMBEDDED:
--   1) Resolve person_id -> master_person_id via silver.person_id_map.
--   2) Normalize local Europe/Berlin wall-clock timestamps to UTC (timestamptz) so joins
--      against UTC tables (movements, labs, vitals) never suffer 1-2h DST shifts.
--   3) Attribute every stay with movements to BOTH:
--        - discharge_dept_unit_id : last department (standard §301 entlassende Fachabteilung)
--        - primary_dept_unit_id   : department with longest stay duration
--      (For 99.3% of stays these are identical; differs only on the 21 inter-dept transfers.)
--   4) Pre-compute clear analytical flags (completed inpatient, in-hospital death,
--      30-day right-censoring after 2026-09-01 06:00).
DROP TABLE IF EXISTS silver.fact_stay;

CREATE TABLE silver.fact_stay AS
WITH clinic_lookup AS (
    -- Quick clinic-level lookup so even stays with 0 movements (drafts/cancelled) have clinic name & IK
    SELECT
        ou.id           AS clinic_unit_id,
        ou.name         AS clinic_name,
        ou.short_name   AS clinic_short_name,
        ext.value       AS hospital_ik
    FROM bronze_registry.org_unit ou
    LEFT JOIN bronze_registry.org_unit_external_id ext
           ON ou.id = ext.unit_id AND ext.id_type = 1
    WHERE ou.unit_type = 1
),
movement_durations AS (
    -- Compute duration of every movement segment in seconds (using snapshot time if still open)
    SELECT
        m.stay_id,
        m.department_unit_id,
        m.ward_unit_id,
        m.valid_from,
        m.valid_until,
        EXTRACT(EPOCH FROM (
            COALESCE(m.valid_until, (s.discharged_at AT TIME ZONE 'Europe/Berlin'), TIMESTAMPTZ '2026-10-01 06:00:00+02')
            - m.valid_from
        )) AS duration_sec
    FROM bronze_registry.stay_unit_movement m
    JOIN bronze_registry.stay s ON m.stay_id = s.id
),
dept_by_discharge AS (
    -- Last department chronologically (entlassende Fachabteilung — German §301 BI standard)
    SELECT
        stay_id,
        department_unit_id AS discharge_dept_unit_id,
        ward_unit_id       AS discharge_ward_unit_id
    FROM (
        SELECT
            stay_id, department_unit_id, ward_unit_id,
            ROW_NUMBER() OVER (
                PARTITION BY stay_id
                ORDER BY valid_from DESC, COALESCE(valid_until, TIMESTAMPTZ '9999-12-31') DESC
            ) AS rn
        FROM movement_durations
    ) x
    WHERE rn = 1
),
dept_by_longest AS (
    -- Department where the patient spent the most total time during the stay
    SELECT
        stay_id,
        department_unit_id AS primary_dept_unit_id
    FROM (
        SELECT
            stay_id,
            department_unit_id,
            ROW_NUMBER() OVER (
                PARTITION BY stay_id
                ORDER BY SUM(duration_sec) DESC, MIN(valid_from) ASC
            ) AS rn
        FROM movement_durations
        GROUP BY stay_id, department_unit_id
    ) y
    WHERE rn = 1
),
movement_stats AS (
    SELECT
        stay_id,
        COUNT(*)                         AS n_movements,
        COUNT(DISTINCT department_unit_id) AS n_distinct_depts
    FROM bronze_registry.stay_unit_movement
    GROUP BY stay_id
)
SELECT
    s.id                                                        AS stay_id,
    pm.master_person_id,
    s.person_id                                                 AS raw_person_id,
    s.clinic_unit_id,
    cl.clinic_name,
    cl.clinic_short_name,
    cl.hospital_ik,
    -- Department attribution (NULL only for draft/cancelled stays with 0 movements)
    dd.discharge_dept_unit_id,
    d_dis.department_name                                       AS discharge_dept_name,
    d_dis.fachabteilung_code_301                                AS discharge_dept_code_301,
    dl.primary_dept_unit_id,
    d_pri.department_name                                       AS primary_dept_name,
    dd.discharge_ward_unit_id,
    COALESCE(ms.n_movements, 0)                                 AS n_movements,
    COALESCE(ms.n_distinct_depts, 0)                            AS n_distinct_depts,
    -- Stay classification
    s.stay_type,
    CASE s.stay_type
        WHEN 1 THEN 'vollstationaer'
        WHEN 2 THEN 'teilstationaer'
        WHEN 3 THEN 'ambulant'
        WHEN 4 THEN 'vorstationaer'
        WHEN 5 THEN 'nachstationaer'
        WHEN 6 THEN 'notfall_ambulant'
        ELSE 'nicht_festgelegt'
    END                                                         AS stay_type_label,
    s.status                                                    AS stay_status,
    CASE s.status
        WHEN 1 THEN 'entwurf'
        WHEN 2 THEN 'geplant'
        WHEN 3 THEN 'aktiv'
        WHEN 4 THEN 'medizinisch_abgeschlossen'
        WHEN 5 THEN 'administrativ_abgeschlossen'
        WHEN 6 THEN 'storniert'
    END                                                         AS stay_status_label,
    s.admission_cause,                                          -- E=Einweisung, N=Notfall, V=Verlegung, G=Geburt
    s.discharge_reason,                                         -- §301 3-digit code (079=Tod)
    -- Local Berlin timestamps (for German calendar month/day reporting)
    s.admitted_at                                               AS admitted_at_local,
    s.discharged_at                                             AS discharged_at_local,
    DATE_TRUNC('month', s.admitted_at)::date                    AS admission_month,
    DATE_TRUNC('month', s.discharged_at)::date                  AS discharge_month,
    -- UTC-normalized timestamps (for accurate cross-service joins with labs/vitals/movements)
    (s.admitted_at   AT TIME ZONE 'Europe/Berlin')              AS admitted_at_utc,
    (s.discharged_at AT TIME ZONE 'Europe/Berlin')              AS discharged_at_utc,
    -- Length of Stay metrics (NULL while still active or draft/cancelled)
    CASE
        WHEN s.admitted_at IS NOT NULL AND s.discharged_at IS NOT NULL
        THEN ROUND(
            (EXTRACT(EPOCH FROM (
                (s.discharged_at AT TIME ZONE 'Europe/Berlin')
                - (s.admitted_at AT TIME ZONE 'Europe/Berlin')
            )) / 3600.0)::numeric, 2
        )
    END                                                         AS los_hours,
    CASE
        WHEN s.admitted_at IS NOT NULL AND s.discharged_at IS NOT NULL
        THEN (s.discharged_at::date - s.admitted_at::date)      -- Calendar days (German §301 Belegungstage)
    END                                                         AS los_calendar_days,
    -- Patient age in whole years at admission
    CASE
        WHEN s.admitted_at IS NOT NULL AND dp.birth_date IS NOT NULL
        THEN EXTRACT(YEAR FROM AGE(s.admitted_at::date, dp.birth_date))::int
    END                                                         AS age_at_admission,
    -- Reusable analytical flags
    (s.stay_type = 1 AND s.status IN (4, 5))                    AS is_completed_inpatient,
    (s.stay_type = 1 AND s.status = 3)                          AS is_active_inpatient,
    (s.status IN (1, 2, 6))                                     AS is_draft_or_cancelled,
    (s.discharge_reason = '079')                                AS is_in_hospital_death,
    -- Right-censored for 30-day readmission: discharged within 30 days of 2026-10-01 06:00 snapshot
    (s.status IN (4, 5) AND s.discharged_at >= TIMESTAMP '2026-09-01 06:00:00') AS is_right_censored_30d
FROM bronze_registry.stay s
JOIN silver.person_id_map pm              ON s.person_id             = pm.raw_person_id
JOIN silver.dim_person dp                 ON pm.master_person_id     = dp.master_person_id
JOIN clinic_lookup cl                     ON s.clinic_unit_id        = cl.clinic_unit_id
LEFT JOIN dept_by_discharge dd            ON s.id                    = dd.stay_id
LEFT JOIN dept_by_longest dl              ON s.id                    = dl.stay_id
LEFT JOIN silver.dim_org_department d_dis ON dd.discharge_dept_unit_id = d_dis.department_unit_id
LEFT JOIN silver.dim_org_department d_pri ON dl.primary_dept_unit_id   = d_pri.department_unit_id
LEFT JOIN movement_stats ms               ON s.id                    = ms.stay_id;

ALTER TABLE silver.fact_stay ADD PRIMARY KEY (stay_id);


-- %% build_fact_finance_case
-- GRAIN: 1 row per finance_case.id (all 2,904 rows from bronze_finance.finance_case).
-- PURPOSE: Billing "Fall" foundation used for Part 3 BI Monthly Report (CMI, Revenue,
--          Verweildauer vs. mean_los).
-- KEY CLEANING RULES EMBEDDED:
--   1) Resolve person_id -> master_person_id (fixes the 52 stale merged person_ids in finance_db).
--   2) Join drg_grouping filtered STRICTLY to `is_current = true` (eliminates 581 duplicate rows).
--   3) Join primary insurance coverage (rank = 1) using insurer.id UUID (never non-unique ik_number!).
DROP TABLE IF EXISTS silver.fact_finance_case;

CREATE TABLE silver.fact_finance_case AS
WITH current_drg AS (
    -- Strictly 1 row per finance_case_id (audit confirmed max 1 is_current=true per case)
    SELECT
        finance_case_id,
        drg_code,
        grouper_version,
        mdc,
        relative_weight,
        effective_weight,
        los_days       AS drg_los_days,
        mean_los       AS drg_mean_los,
        lower_los_limit,
        upper_los_limit,
        revenue_eur,
        grouped_at
    FROM bronze_finance.drg_grouping
    WHERE is_current = true
),
primary_coverage AS (
    -- Rank=1 primary insurer per billing case; join insurer strictly on UUID id (not ik_number)
    SELECT
        ca.finance_case_id,
        c.coverage_type,
        ins.id           AS insurer_id,
        ins.name         AS insurer_name,
        ins.ik_number    AS insurer_ik,
        ins.insurer_kind
    FROM bronze_finance.coverage_assignment ca
    JOIN bronze_finance.coverage c    ON ca.coverage_id = c.id
    LEFT JOIN bronze_finance.insurer ins ON c.insurer_id = ins.id
    WHERE ca.rank = 1
),
clinic_by_ik AS (
    SELECT ou.id AS clinic_unit_id, ou.name AS clinic_name, ext.value AS hospital_ik
    FROM bronze_registry.org_unit ou
    JOIN bronze_registry.org_unit_external_id ext
      ON ou.id = ext.unit_id AND ext.id_type = 1
    WHERE ou.unit_type = 1
)
SELECT
    fc.id                                  AS finance_case_id,
    fc.case_number,
    pm.master_person_id,
    fc.person_id                           AS raw_person_id,
    fc.hospital_ik,
    ck.clinic_unit_id,
    ck.clinic_name,
    fc.case_kind,                          -- 1=vollstationaer, 2=teilstat, 3=ambulant, 4=vor-/nachstat
    fc.status                              AS case_status, -- 1=open, 2=coded, 3=billed, 4=cancelled
    CASE fc.status
        WHEN 1 THEN 'offen'
        WHEN 2 THEN 'kodiert'
        WHEN 3 THEN 'abgerechnet'
        WHEN 4 THEN 'storniert'
    END                                    AS case_status_label,
    (fc.status = 4)                        AS is_cancelled,
    (fc.case_kind = 1 AND fc.status IN (2, 3)) AS is_coded_or_billed_inpatient,
    fc.created_at                          AS created_at_utc,
    -- Current DRG metrics (NULL for open/cancelled/outpatient cases)
    (d.finance_case_id IS NOT NULL)        AS has_current_drg,
    d.drg_code,
    d.grouper_version,
    d.mdc,
    d.relative_weight,
    d.effective_weight,
    d.drg_los_days,
    d.drg_mean_los,
    d.lower_los_limit,
    d.upper_los_limit,
    d.revenue_eur,
    d.grouped_at                           AS drg_grouped_at_utc,
    -- Primary insurance
    pc.coverage_type,
    pc.insurer_id,
    pc.insurer_name,
    pc.insurer_ik
FROM bronze_finance.finance_case fc
JOIN silver.person_id_map pm      ON fc.person_id   = pm.raw_person_id
LEFT JOIN clinic_by_ik ck         ON fc.hospital_ik = ck.hospital_ik
LEFT JOIN current_drg d           ON fc.id          = d.finance_case_id
LEFT JOIN primary_coverage pc     ON fc.id          = pc.finance_case_id;

ALTER TABLE silver.fact_finance_case ADD PRIMARY KEY (finance_case_id);


-- %% build_bridge_stay_finance_case
-- GRAIN: 1 row per (stay_id, finance_case_id) link.
-- PURPOSE: Unify official interface links (finance_case_stay) with our audited fallback
--          matching rule that recovers 89 of 90 missing real-stay links (max gap 39 min).
-- TRANSPARENCY FLAGS:
--   - link_source       : 'interface_bridge' vs 'fallback_person_ik_time'
--   - is_cancelled_case : true for the 25 Storno duplicates (status=4), so downstream queries
--                         simply filter `WHERE NOT is_cancelled_case` for clean 1-case-per-stay!
--   - is_fallzusammenfuehrung : true when >1 stay rolls into 1 active finance_case (11 cases).
DROP TABLE IF EXISTS silver.bridge_stay_finance_case;

CREATE TABLE silver.bridge_stay_finance_case AS
WITH interface_links AS (
    -- Source A: Explicit links populated by the registry <-> finance interface
    SELECT
        fcs.stay_id,
        fcs.finance_case_id,
        'interface_bridge'::text AS link_source,
        NULL::numeric            AS fallback_diff_hours
    FROM bronze_finance.finance_case_stay fcs
),
unlinked_real_stays AS (
    -- Real stays (not draft/planned/cancelled) absent from finance_case_stay
    SELECT s.stay_id, s.master_person_id, s.hospital_ik, s.admitted_at_utc
    FROM silver.fact_stay s
    LEFT JOIN interface_links il ON s.stay_id = il.stay_id
    WHERE il.stay_id IS NULL
      AND NOT s.is_draft_or_cancelled
),
unlinked_cases AS (
    -- Non-cancelled finance cases absent from finance_case_stay
    SELECT fc.finance_case_id, fc.master_person_id, fc.hospital_ik, fc.created_at_utc
    FROM silver.fact_finance_case fc
    LEFT JOIN interface_links il ON fc.finance_case_id = il.finance_case_id
    WHERE il.finance_case_id IS NULL
      AND NOT fc.is_cancelled
),
fallback_candidates AS (
    -- Match on resolved master_person_id + hospital_ik + created_at within +/-48h of admission
    SELECT
        us.stay_id,
        uc.finance_case_id,
        ABS(EXTRACT(EPOCH FROM (uc.created_at_utc - us.admitted_at_utc)) / 3600.0) AS diff_hours,
        -- Rank per stay AND per finance_case to guarantee a strict 1:1 fallback match
        ROW_NUMBER() OVER (
            PARTITION BY us.stay_id
            ORDER BY ABS(EXTRACT(EPOCH FROM (uc.created_at_utc - us.admitted_at_utc)))
        ) AS rn_stay,
        ROW_NUMBER() OVER (
            PARTITION BY uc.finance_case_id
            ORDER BY ABS(EXTRACT(EPOCH FROM (uc.created_at_utc - us.admitted_at_utc)))
        ) AS rn_case
    FROM unlinked_real_stays us
    JOIN unlinked_cases uc
      ON us.master_person_id = uc.master_person_id
     AND us.hospital_ik      = uc.hospital_ik
     AND ABS(EXTRACT(EPOCH FROM (uc.created_at_utc - us.admitted_at_utc)) / 3600.0) <= 48
),
fallback_links AS (
    SELECT
        stay_id,
        finance_case_id,
        'fallback_person_ik_time'::text AS link_source,
        ROUND(diff_hours::numeric, 2)   AS fallback_diff_hours
    FROM fallback_candidates
    WHERE rn_stay = 1 AND rn_case = 1
),
all_links AS (
    SELECT * FROM interface_links
    UNION ALL
    SELECT * FROM fallback_links
),
case_stay_counts AS (
    -- Count how many physical stays roll into each non-cancelled finance_case (FZF detection)
    SELECT
        al.finance_case_id,
        COUNT(DISTINCT al.stay_id) AS n_stays_in_case
    FROM all_links al
    JOIN silver.fact_finance_case fc ON al.finance_case_id = fc.finance_case_id
    WHERE NOT fc.is_cancelled
    GROUP BY al.finance_case_id
)
SELECT
    al.stay_id,
    al.finance_case_id,
    al.link_source,
    al.fallback_diff_hours,
    fc.is_cancelled                                  AS is_cancelled_case,
    COALESCE(csc.n_stays_in_case, 0)                 AS n_stays_in_case,
    (COALESCE(csc.n_stays_in_case, 0) > 1)           AS is_fallzusammenfuehrung
FROM all_links al
JOIN silver.fact_finance_case fc  ON al.finance_case_id = fc.finance_case_id
LEFT JOIN case_stay_counts csc    ON al.finance_case_id = csc.finance_case_id;

ALTER TABLE silver.bridge_stay_finance_case ADD PRIMARY KEY (stay_id, finance_case_id);


-- %% verify_silver_core
-- Quick post-build verification scorecard to confirm exact row counts & zero fan-out!
SELECT 'silver.person_id_map (total raw -> unique master)' AS check_name,
       COUNT(*)::text || ' -> ' || COUNT(DISTINCT master_person_id)::text AS result
FROM silver.person_id_map
UNION ALL
SELECT 'silver.person_id_map breakdown',
       STRING_AGG(resolution_source || '=' || cnt::text, ', ' ORDER BY resolution_source)
FROM (SELECT resolution_source, COUNT(*) AS cnt FROM silver.person_id_map GROUP BY resolution_source) x
UNION ALL
SELECT 'silver.dim_person (rows / implausible_age / death_reconciled)',
       COUNT(*)::text || ' / ' || COUNT(*) FILTER (WHERE dq_implausible_age)::text
       || ' / ' || COUNT(*) FILTER (WHERE dq_death_flag_reconciled)::text
FROM silver.dim_person
UNION ALL
SELECT 'silver.dim_org_department (departments / clinics)',
       COUNT(*)::text || ' / ' || COUNT(DISTINCT clinic_unit_id)::text
FROM silver.dim_org_department
UNION ALL
SELECT 'silver.fact_stay (total / completed_inpatient / deaths)',
       COUNT(*)::text || ' / ' || COUNT(*) FILTER (WHERE is_completed_inpatient)::text
       || ' / ' || COUNT(*) FILTER (WHERE is_in_hospital_death)::text
FROM silver.fact_stay
UNION ALL
SELECT 'silver.fact_finance_case (total / non-cancelled / has_drg)',
       COUNT(*)::text || ' / ' || COUNT(*) FILTER (WHERE NOT is_cancelled)::text
       || ' / ' || COUNT(*) FILTER (WHERE has_current_drg)::text
FROM silver.fact_finance_case
UNION ALL
SELECT 'silver.bridge_stay_finance_case (by link_source)',
       STRING_AGG(link_source || '=' || cnt::text, ', ' ORDER BY link_source)
FROM (SELECT link_source, COUNT(*) AS cnt FROM silver.bridge_stay_finance_case GROUP BY link_source) y
UNION ALL
SELECT 'ASSERT: non-cancelled stays with >1 finance_case (must be 0)',
       COUNT(*)::text
FROM (
    SELECT stay_id FROM silver.bridge_stay_finance_case
    WHERE NOT is_cancelled_case
    GROUP BY stay_id HAVING COUNT(*) > 1
) z;
