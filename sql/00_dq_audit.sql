

-- =====================================================================
-- FILE: sql/00_dq_audit.sql
-- PHASE 1: Read-only Data Quality Audit across all 4 Bronze Schemas
--
-- PURPOSE:
--   Systematically measure anomalies in the untouched raw tables BEFORE
--   writing our Silver integration rules (Case Part 1 & Part 2).
--
-- SYNTAX NOTE:
--   Each "-- %% <block_name>" line is a cell delimiter parsed by
--   src/db_utils.py -> parse_sql_blocks() so Spyder can execute one
--   check at a time and store each result as a Pandas DataFrame.
-- =====================================================================
-- cell-176

-- =====================================================================
-- SECTION 1: PERSON MERGES, CROSS-DB ORPHANS & IDENTIFIERS
-- =====================================================================

-- %% person_merge_consistency
-- WHY: Verify whether person.is_merged (boolean flag) agrees 100% with the
--      person_merge mapping table (source_person_id -> target_person_id).
-- HOW: Two LEFT JOINs check whether each person appears as a merged-away
--      "source" or as a surviving "target". Because COUNT(col) ignores NULLs,
--      it counts only rows where the LEFT JOIN actually found a match.
SELECT
    p.is_merged,                                                -- Flag stored on registry_db.person
    COUNT(*) AS n_persons,                                      -- Total persons in each flag group
    COUNT(pm.source_person_id) AS in_person_merge_as_source,    -- Should equal n_persons when is_merged = true
    COUNT(pm2.target_person_id) AS in_person_merge_as_target    -- Surviving master records that absorbed another ID
FROM bronze_registry.person p
LEFT JOIN bronze_registry.person_merge pm
       ON p.id = pm.source_person_id                            -- Match if this person was merged away
LEFT JOIN (
    -- DISTINCT ensures a target who absorbed 2+ source records does not
    -- multiply rows in the LEFT JOIN (prevents fan-out inflation).
    SELECT DISTINCT target_person_id
    FROM bronze_registry.person_merge
) pm2
       ON p.id = pm2.target_person_id
GROUP BY p.is_merged;


-- %% person_chained_merges
-- WHY: Check for multi-hop merge chains (Person A -> merged into B -> later merged into C).
--      If chains exist (>0 rows), our Silver person_id_map needs a RECURSIVE CTE;
--      if 0 rows, a simple 1-hop LEFT JOIN is sufficient.
-- HOW: Self-join person_merge to itself where hop 1's target is hop 2's source.
SELECT
    m1.source_person_id,
    m1.target_person_id AS hop1_target,
    m2.target_person_id AS hop2_target
FROM bronze_registry.person_merge m1
JOIN bronze_registry.person_merge m2
  ON m1.target_person_id = m2.source_person_id;


-- %% person_cross_db_orphans
-- WHY: Microservices do not enforce cross-DB foreign keys; other services rely on
--      asynchronous person.merge events. Here we measure how many rows in clinical,
--      observation, and finance still point to old merged-away person_ids (or unknown IDs).
-- HOW: 1) CTE 'all_refs' stacks person_id from all 10 tables via UNION ALL
--         (like pd.concat([...]) — faster than UNION because it does not deduplicate).
--      2) LEFT JOIN to person (checks existence) and person_merge (checks stale merged ID).
--      3) FILTER (WHERE ...) counts only the problem rows per source table.
WITH all_refs AS (
    SELECT 'registry.stay'              AS tbl, person_id FROM bronze_registry.stay
    UNION ALL SELECT 'clinical.condition_entry', person_id FROM bronze_clinical.condition_entry
    UNION ALL SELECT 'clinical.surgery',         person_id FROM bronze_clinical.surgery
    UNION ALL SELECT 'clinical.medication_order',person_id FROM bronze_clinical.medication_order
    UNION ALL SELECT 'clinical.medication_admin',person_id FROM bronze_clinical.medication_admin
    UNION ALL SELECT 'clinical.allergy',         person_id FROM bronze_clinical.allergy
    UNION ALL SELECT 'obs.obs_value',            person_id FROM bronze_observation.obs_value
    UNION ALL SELECT 'obs.lab_report',           person_id FROM bronze_observation.lab_report
    UNION ALL SELECT 'finance.finance_case',     person_id FROM bronze_finance.finance_case
    UNION ALL SELECT 'finance.coverage',         person_id FROM bronze_finance.coverage
)
SELECT
    r.tbl,
    COUNT(*) AS total_rows,
    COUNT(*) FILTER (WHERE pm.source_person_id IS NOT NULL) AS points_to_merged_source, -- Stale pre-merge ID
    COUNT(*) FILTER (WHERE p.id IS NULL)                    AS unknown_person_id        -- Missing from person table
FROM all_refs r
LEFT JOIN bronze_registry.person p
       ON r.person_id = p.id
LEFT JOIN bronze_registry.person_merge pm
       ON r.person_id = pm.source_person_id
GROUP BY r.tbl
ORDER BY r.tbl;


-- %% person_duplicate_identifiers
-- WHY: Detect UNMERGED duplicate patients who share the same KVNR (1), MRN (2), or PKV (3)
--      across two active (non-merged) person records.
-- HOW: Inner subquery groups active persons by (id_type, identifier value) and keeps
--      only values shared by >1 distinct person (HAVING). Outer query summarizes per id_type.
SELECT
    pi.id_type,                                 -- 1=KVNR, 2=MRN, 3=PKV
    COUNT(*) AS n_duplicated_values,            -- How many distinct identifier values are duplicated
    SUM(cnt) AS total_person_rows               -- Total active person records involved
FROM (
    SELECT
        pi.id_type,
        pi.value,
        COUNT(DISTINCT pi.person_id) AS cnt
    FROM bronze_registry.person_identifier pi
    JOIN bronze_registry.person p ON pi.person_id = p.id
    WHERE NOT p.is_merged                       -- Ignore already-merged historical records
    GROUP BY pi.id_type, pi.value
    HAVING COUNT(DISTINCT pi.person_id) > 1     -- Keep only collisions across multiple persons
) pi
GROUP BY pi.id_type;


-- %% person_unmerged_name_dob_dups
-- WHY: Catch potential unmerged duplicates even when identifiers differ or are missing,
--      using exact (given_name + family_name + birth_date) matching among active persons.
-- HOW: Inner subquery finds (name, birth_date) combos with >1 active person;
--      outer query counts how many duplicate groups exist.
SELECT
    COUNT(*) AS n_dup_groups,                   -- Number of distinct name+DOB collisions
    SUM(cnt) AS total_persons_in_groups         -- Total active person rows inside those collisions
FROM (
    SELECT pn.given_name, pn.family_name, p.birth_date, COUNT(*) AS cnt
    FROM bronze_registry.person p
    JOIN bronze_registry.person_name pn ON p.name_id = pn.id
    WHERE NOT p.is_merged
    GROUP BY pn.given_name, pn.family_name, p.birth_date
    HAVING COUNT(*) > 1
) d;


-- =====================================================================
-- SECTION 2: ORGANIZATION HIERARCHY & STAY MOVEMENTS
-- =====================================================================

-- %% org_unit_summary
-- WHY: Verify all 4 organizational hierarchy levels (1=Clinic/Haus, 2=Division/Bereich,
--      3=Department/Fachabteilung, 4=Ward/Station), check for soft-deleted units,
--      and see where bed_count is actually populated.
SELECT
    unit_type,                                  -- 1=Haus, 2=Bereich, 3=Fachabteilung, 4=Station
    is_deleted,
    COUNT(*) AS n_units,
    COUNT(bed_count) AS has_bed_count           -- Non-NULL count of bed_count
FROM bronze_registry.org_unit
GROUP BY unit_type, is_deleted
ORDER BY unit_type, is_deleted;


-- %% org_multi_parent_wards
-- WHY: The Data Dictionary warns that one ward (e.g., interdisciplinary IMC) can belong
--      to multiple Fachabteilungen. Joining wards -> parents directly would duplicate cases.
-- HOW: Group org_unit_parent by child unit and list all parent names when count > 1.
SELECT
    ou.unit_type,
    ou.name,
    COUNT(op.parent_unit_id) AS n_parents,
    STRING_AGG(p.name, ' | ' ORDER BY p.name) AS parent_names -- Readable list of all parents
FROM bronze_registry.org_unit_parent op
JOIN bronze_registry.org_unit ou ON op.unit_id = ou.id        -- Child unit details
JOIN bronze_registry.org_unit p  ON op.parent_unit_id = p.id  -- Parent unit details
GROUP BY ou.id, ou.unit_type, ou.name
HAVING COUNT(op.parent_unit_id) > 1;


-- %% stay_movement_counts
-- WHY: Measure how many stays have 0 movements (missing department), 1 movement (simple),
--      or >1 distinct departments (inter-department transfers requiring an attribution rule
--      for the Part 3 BI report).
-- HOW: CTE 'mv' computes movement & distinct department counts per stay (using LEFT JOIN
--      so stays with 0 movements are preserved); outer query builds a frequency distribution.
WITH mv AS (
    SELECT
        s.id AS stay_id,
        COUNT(m.id) AS n_movements,
        COUNT(DISTINCT m.department_unit_id) AS n_depts
    FROM bronze_registry.stay s
    LEFT JOIN bronze_registry.stay_unit_movement m ON s.id = m.stay_id
    GROUP BY s.id
)
SELECT
    n_movements,
    n_depts,
    COUNT(*) AS n_stays
FROM mv
GROUP BY n_movements, n_depts
ORDER BY n_movements, n_depts;


-- =====================================================================
-- SECTION 3: STAYS, STATUSES, TIMESTAMPS, MORTALITY & RIGHT-CENSORING
-- =====================================================================

-- %% stay_type_status
-- WHY: Separate inpatient (stay_type=1 vollstationär) from outpatient/emergency stays,
--      and quantify drafts (1), planned (2), still-active (3), closed (4,5), and cancelled (6).
--      Also checks whether admitted_at/discharged_at completeness matches each status.
SELECT
    stay_type,                                  -- 1=vollstationär, 2=teilstationär, 3=ambulant, 6=Notfall amb.
    status,                                     -- 1=Entwurf, 2=geplant, 3=aktiv, 4=med. abg., 5=adm. abg., 6=storniert
    COUNT(*) AS n_stays,
    COUNT(admitted_at) AS has_admitted,         -- Non-NULL admitted_at count
    COUNT(discharged_at) AS has_discharged      -- Non-NULL discharged_at count
FROM bronze_registry.stay
GROUP BY stay_type, status
ORDER BY stay_type, status;


-- %% stay_date_anomalies
-- WHY: Check logical timestamp validity against the known dataset snapshot
--      (01.10.2026 06:00 local time) AND measure right-censoring for Part 4:
--      patients discharged after 01.09.2026 06:00 lack a full 30-day readmission window.
-- HOW: Single-row summary using PostgreSQL FILTER (WHERE ...) for each audit rule.
SELECT
    COUNT(*) FILTER (WHERE discharged_at < admitted_at)                       AS discharged_before_admitted,
    COUNT(*) FILTER (WHERE admitted_at   > TIMESTAMP '2026-10-01 06:00:00')   AS admitted_after_snapshot,
    COUNT(*) FILTER (WHERE discharged_at > TIMESTAMP '2026-10-01 06:00:00')   AS discharged_after_snapshot,
    COUNT(*) FILTER (WHERE status IN (4, 5) AND discharged_at IS NULL)        AS closed_stay_missing_discharge,
    COUNT(*) FILTER (WHERE status = 3       AND discharged_at IS NOT NULL)    AS active_stay_has_discharge,
    COUNT(*) FILTER (WHERE discharged_at >= TIMESTAMP '2026-09-01 06:00:00'
                       AND status IN (4, 5))                                  AS discharged_in_last_30d
FROM bronze_registry.stay;


-- %% stay_mortality_consistency
-- WHY: Quantify in-hospital deaths (discharge_reason = '079' — a competing risk that must
--      be excluded from the 30-day readmission denominator in Part 4) and verify whether
--      discharge_reason='079' always aligns with person.is_deceased = true.
SELECT
    s.discharge_reason,                         -- §301 code: 019=regular, 069=transfer, 079=death, 109=nursing home
    p.is_deceased,
    COUNT(*) AS n_stays
FROM bronze_registry.stay s
JOIN bronze_registry.person p ON s.person_id = p.id
GROUP BY s.discharge_reason, p.is_deceased
ORDER BY n_stays DESC;


-- %% stay_date_range
-- WHY: Confirm the actual earliest and latest admission/discharge timestamps in the extract.
SELECT
    MIN(admitted_at)   AS min_adm,
    MAX(admitted_at)   AS max_adm,
    MIN(discharged_at) AS min_dis,
    MAX(discharged_at) AS max_dis
FROM bronze_registry.stay;


-- =====================================================================
-- SECTION 4: FINANCE CASES, BRIDGE GAPS, DRG GROUPINGS & INSURERS
-- =====================================================================

-- %% finance_case_status
-- WHY: Quantify billing cases by type (1=vollstationär..4=vor-/nachstationär) and status
--      (1=offen, 2=kodiert, 3=abgerechnet, 4=storniert) to separate valid billed/coded cases
--      from cancellations and open coding backlog.
SELECT
    case_kind,                                  -- 1=vollstationär, 2=teilstationär, 3=ambulant, 4=vor-/nachstat.
    status,                                     -- 1=offen, 2=kodiert, 3=abgerechnet, 4=storniert
    COUNT(*) AS n_cases
FROM bronze_finance.finance_case
GROUP BY case_kind, status
ORDER BY case_kind, status;


-- %% finance_bridge_coverage
-- WHY: Directly answers Part 1 ("Wo reichen die Schlüssel nicht aus?"). Measures:
--      - How many stays & finance cases are linked via finance_case_stay
--      - How many finance cases merge multiple stays (Fallzusammenführung / FZF)
--      - Whether any stay links to >1 finance case, or any bridge row is an orphan.
-- HOW: Scalar subqueries inside one SELECT produce a compact 1-row scorecard.
SELECT
    (SELECT COUNT(*) FROM bronze_registry.stay)                               AS total_stays,
    (SELECT COUNT(DISTINCT stay_id) FROM bronze_finance.finance_case_stay)    AS stays_in_bridge,
    (SELECT COUNT(*) FROM bronze_finance.finance_case)                        AS total_finance_cases,
    (SELECT COUNT(DISTINCT finance_case_id) FROM bronze_finance.finance_case_stay) AS cases_in_bridge,
    (SELECT COUNT(*) FROM (
        SELECT finance_case_id FROM bronze_finance.finance_case_stay
        GROUP BY finance_case_id HAVING COUNT(*) > 1
    ) x)                                                                      AS cases_with_multiple_stays_fzf,
    (SELECT COUNT(*) FROM (
        SELECT stay_id FROM bronze_finance.finance_case_stay
        GROUP BY stay_id HAVING COUNT(*) > 1
    ) y)                                                                      AS stays_with_multiple_cases,
    (SELECT COUNT(*)
     FROM bronze_finance.finance_case_stay fcs
     LEFT JOIN bronze_registry.stay s ON fcs.stay_id = s.id
     WHERE s.id IS NULL)                                                      AS bridge_orphan_stay_ids;


-- %% finance_unlinked_stays
-- WHY: Inspect WHICH stays are missing from finance_case_stay. Are they just cancelled/draft
--      stays (expected) or completed inpatient stays (missing interface links requiring
--      a fallback join rule in Silver)?
-- HOW: Anti-join (LEFT JOIN ... WHERE fcs.stay_id IS NULL) grouped by stay_type & status.
SELECT
    s.stay_type,
    s.status,
    COUNT(*) AS n_unlinked_stays
FROM bronze_registry.stay s
LEFT JOIN bronze_finance.finance_case_stay fcs ON s.id = fcs.stay_id
WHERE fcs.stay_id IS NULL                       -- Keeps only stays absent from the bridge table
GROUP BY s.stay_type, s.status
ORDER BY n_unlinked_stays DESC;


-- %% finance_drg_multiplicity
-- WHY: Each grouper run inserts a row into drg_grouping. Check:
--      1) How many cases have multiple historical DRG rows (fan-out trap if you forget is_current)
--      2) Whether any case has >1 row with is_current = true (data bug!) or 0 current rows.
-- HOW: CTE 'g' counts total vs. current DRG rows per finance_case; outer query groups patterns.
WITH g AS (
    SELECT
        fc.id,
        fc.case_kind,
        fc.status,
        COUNT(d.id) AS total_drg_rows,
        COUNT(d.id) FILTER (WHERE d.is_current) AS current_drg_rows
    FROM bronze_finance.finance_case fc
    LEFT JOIN bronze_finance.drg_grouping d ON fc.id = d.finance_case_id
    GROUP BY fc.id, fc.case_kind, fc.status
)
SELECT
    case_kind,
    status,
    total_drg_rows,
    current_drg_rows,
    COUNT(*) AS n_cases
FROM g
GROUP BY case_kind, status, total_drg_rows, current_drg_rows
ORDER BY case_kind, status, total_drg_rows, current_drg_rows;


-- %% finance_drg_sanity
-- WHY: Sanity-check DRG numeric columns used for Part 3 BI KPIs (CMI, Verweildauer-Index,
--      Revenue) and verify the implied Basisfallwert (fictitious: €4,480 in 2025, €4,620 in 2026).
-- HOW: NULLIF(d.effective_weight, 0) avoids division-by-zero if any weight is 0;
--      EXTRACT(YEAR FROM ...)::int pulls the calendar year from grouped_at.
SELECT
    EXTRACT(YEAR FROM d.grouped_at)::int                                       AS grouped_year,
    COUNT(*)                                                                   AS n_current_drgs,
    COUNT(*) FILTER (WHERE d.effective_weight <= 0 OR d.effective_weight IS NULL) AS bad_weight,
    COUNT(*) FILTER (WHERE d.mean_los         <= 0 OR d.mean_los IS NULL)      AS bad_mean_los,
    COUNT(*) FILTER (WHERE d.los_days          < 0 OR d.los_days IS NULL)      AS bad_los_days,
    ROUND(MIN(d.revenue_eur / NULLIF(d.effective_weight, 0)), 2)               AS min_implied_bfw,
    ROUND(MAX(d.revenue_eur / NULLIF(d.effective_weight, 0)), 2)               AS max_implied_bfw
FROM bronze_finance.drg_grouping d
WHERE d.is_current                              -- Audit only the active grouper result per case
GROUP BY EXTRACT(YEAR FROM d.grouped_at)::int
ORDER BY grouped_year;


-- %% finance_duplicate_insurer_ik
-- WHY: Schema comment warns insurer.ik_number is NOT unique. Identify exact collisions so
--      we always join insurers on insurer.id (UUID), never on ik_number.
SELECT
    ik_number,
    COUNT(*) AS n_insurers,
    STRING_AGG(name, ' | ') AS names
FROM bronze_finance.insurer
GROUP BY ik_number
HAVING COUNT(*) > 1 OR ik_number IS NULL;


-- =====================================================================
-- SECTION 5: CLINICAL DIAGNOSES, HEART FAILURE (I50) & SURGERY LATERALITY
-- =====================================================================

-- %% clinical_condition_versioning
-- WHY: clinical_db stores every historical version and revision of a diagnosis as a separate row.
--      Quantify how many rows are disabled/draft/cancelled/deleted vs. truly active
--      (version_status=0 ACTIVE, revision_status=1 ACTIVE, is_deleted=false).
SELECT
    version_status,                             -- 0=ACTIVE, 1=CANCELLED, 2=EDITABLE
    revision_status,                            -- 0=DISABLED, 1=ACTIVE, 2=EDITABLE
    is_deleted,
    COUNT(*) AS n_rows
FROM bronze_clinical.condition_entry
GROUP BY version_status, revision_status, is_deleted
ORDER BY n_rows DESC;


-- %% clinical_hf_i50
-- WHY: Inspect all Heart Failure (ICD-10-GM 'I50%') records in clinical_db across active vs.
--      inactive revisions and across certainty levels (1=excluded 'A', 2=suspected 'V',
--      3=confirmed 'G', 4=status post 'Z') to define our Part 4 cohort rigorously.
-- HOW: GROUP BY 1, 2, 3 is PostgreSQL shorthand for grouping by the 1st, 2nd, and 3rd
--      expressions in the SELECT list.
SELECT
    (ce.version_status = 0 AND ce.revision_status = 1 AND NOT ce.is_deleted) AS is_active_entry,
    cd.certainty,                               -- 0=none, 1=excluded(A), 2=suspected(V), 3=confirmed(G), 4=Z.n.(Z)
    cc.code,                                    -- e.g., I50.01, I50.13, I50.14
    COUNT(*) AS n_rows,
    COUNT(DISTINCT ce.stay_id) AS n_stays,
    COUNT(DISTINCT ce.person_id) AS n_raw_persons
FROM bronze_clinical.condition_entry ce
JOIN bronze_clinical.condition_detail cd ON ce.detail_id = cd.id
JOIN bronze_clinical.condition_code cc   ON cd.id = cc.detail_id
WHERE cc.code_system = 2                        -- 2 = ICD-10-GM (excludes Alpha-ID=1 and Orpha=3)
  AND cc.code LIKE 'I50%'                       -- '%' is SQL wildcard matching any suffix (like str.startswith('I50'))
GROUP BY 1, 2, 3
ORDER BY 1 DESC, 2, 3;


-- %% finance_hf_i50
-- WHY: Compare Heart Failure ('I50%') counts in billing diagnoses (finance_db.coded_diagnosis)
--      split by Hauptdiagnose (HD) vs. Nebendiagnose (ND) against clinical_db above.
--      Differences inform how we define the Part 4 Heart Failure cohort (HD vs. HD+ND).
SELECT
    diag_type,                                  -- 'HD' = Hauptdiagnose, 'ND' = Nebendiagnose
    certainty,                                  -- 'G' gesichert, 'V' Verdacht, 'A' ausgeschlossen, 'Z' Zustand nach
    icd_code,
    COUNT(*) AS n_rows,
    COUNT(DISTINCT finance_case_id) AS n_cases
FROM bronze_finance.coded_diagnosis
WHERE icd_code LIKE 'I50%'
GROUP BY diag_type, certainty, icd_code
ORDER BY diag_type, certainty, icd_code;


-- %% clinical_surgery_laterality_swap
-- WHY: Schema comments reveal flipped laterality codes between two microservices:
--        clinical_db.surgery.laterality         : 1 = LEFT,  2 = RIGHT, 3 = both
--        finance_db.coded_procedure.laterality  : 1 = RIGHT, 2 = LEFT,  3 = both
--      Cross-tabulate linked rows to see if the interface translated them properly or copied
--      raw integers (a classic silent clinical safety/DQ bug).
SELECT
    s.laterality  AS surgery_lat_1L_2R,
    cp.laterality AS coded_proc_lat_1R_2L,
    COUNT(*)      AS n_linked
FROM bronze_finance.coded_procedure cp
JOIN bronze_clinical.surgery s ON cp.surgery_id = s.id
GROUP BY s.laterality, cp.laterality
ORDER BY n_linked DESC;


-- %% clinical_surgery_status
-- WHY: Check surgery statuses (2=completed, 3=cancelled), whether timestamps are real
--      documented times (start_documented=true) vs. schedule estimates, and catch
--      impossible durations (end_time < start_time).
SELECT
    status,                                     -- 0=none, 1=open, 2=completed, 3=cancelled, 4=in progress
    start_documented,                           -- false = calculated from OR schedule; true = actual OR timestamp
    COUNT(*) AS n_surgeries,
    COUNT(*) FILTER (WHERE end_time < start_time) AS end_before_start
FROM bronze_clinical.surgery
GROUP BY status, start_documented
ORDER BY status, start_documented;


-- =====================================================================
-- SECTION 6: OBSERVATION DB — LABS (ANALYTES, UNITS, CEILINGS) & VITALS
-- =====================================================================

-- %% obs_all_analytes
-- WHY: Critical for Part 4 (NT-proBNP & renal confounders like creatinine).
--      With only 14 analytes total, inspect ALL of them broken down by sending_lab and unit_text:
--      1) Spot split analyte rows (same lab test arriving under 2 IDs from the 2 lab systems)
--      2) Spot unit mismatches (e.g., pg/mL vs. ng/L vs. pmol/L)
--      3) Spot assay ceilings stored in text_value (e.g., '>35000', '<5') where numeric_value is NULL!
SELECT
    a.short_key,                                -- Lab's internal OBX-3 code
    a.name,
    a.loinc_code,                               -- NULL when lab omitted LOINC and created a separate analyte
    lrp.sending_lab,                            -- Zentrallabor Nordstadt vs. MVZ Labor Hafen
    lr.unit_text,                               -- Reported measurement unit
    COUNT(*) AS n_total,
    COUNT(*) FILTER (
        WHERE NOT lr.superseded                 -- Exclude corrected-away rows
          AND lr.status = 2                     -- Final result only
          AND lrp.status = 2                    -- Final report only
    ) AS n_final_active,
    COUNT(lr.numeric_value) AS n_numeric,       -- Rows with numeric measurement
    COUNT(lr.text_value)    AS n_text,          -- Rows with text measurement (e.g., '>35000')
    MIN(lr.numeric_value)   AS min_num,
    MAX(lr.numeric_value)   AS max_num,
    STRING_AGG(DISTINCT lr.text_value, ', ')
        FILTER (WHERE lr.text_value IS NOT NULL) AS sample_text_vals
FROM bronze_observation.analyte a
LEFT JOIN bronze_observation.lab_result lr  ON a.id = lr.analyte_id
LEFT JOIN bronze_observation.lab_panel  lp  ON lr.panel_id = lp.id
LEFT JOIN bronze_observation.lab_report lrp ON lp.report_id = lrp.id
GROUP BY a.id, a.short_key, a.name, a.loinc_code, lrp.sending_lab, lr.unit_text
ORDER BY a.name, lrp.sending_lab, lr.unit_text;


-- %% obs_lab_report_linkage
-- WHY: Labs link ONLY to finance_case_id (never stay_id). Check how many reports are
--      preliminary/cancelled (status != 2), missing finance_case_id, or pointing to an
--      orphan finance_case_id not found in bronze_finance.finance_case.
SELECT
    lrp.status,                                 -- 1=preliminary, 2=final, 3=cancelled, 4=registered, 5=in progress
    COUNT(*) AS n_reports,
    COUNT(*) FILTER (WHERE lrp.finance_case_id IS NULL)                     AS missing_fc_id,
    COUNT(*) FILTER (WHERE lrp.finance_case_id IS NOT NULL AND fc.id IS NULL) AS orphan_fc_id
FROM bronze_observation.lab_report lrp
LEFT JOIN bronze_finance.finance_case fc ON lrp.finance_case_id = fc.id
GROUP BY lrp.status
ORDER BY lrp.status;


-- %% obs_lab_result_flags
-- WHY: Quantify preliminary (1), final (2), and withdrawn (3) lab results, plus how many
--      rows were replaced by later HL7 corrections (superseded = true).
SELECT
    status,                                     -- 1=preliminary, 2=final, 3=withdrawn
    superseded,                                 -- true = replaced by a newer row with same group_id
    COUNT(*) AS n_results
FROM bronze_observation.lab_result
GROUP BY status, superseded
ORDER BY status, superseded;


-- %% obs_lab_timezone_check
-- WHY: Empirically PROVE the mixed timezone behavior documented in the schema:
--        collected_at = timestamp WITHOUT time zone (local Europe/Berlin wall-clock)
--        received_at  = timestamptz (UTC)
--      When we attach 'Europe/Berlin' to collected_at, received_at should occur AFTER
--      collected_at (positive turnaround time). Treating collected_at naively as UTC causes
--      impossible negative turnaround times (received BEFORE collected by 1-2 hours).
-- HOW: In PostgreSQL, applying AT TIME ZONE 'Europe/Berlin' to a naive timestamp interprets
--      it as Berlin local time and converts it to a UTC-aligned timestamptz.
--      EXTRACT(EPOCH FROM interval) returns total seconds; / 60.0 converts to minutes.
SELECT
    sending_lab,
    COUNT(*) AS n_reports,
    ROUND(
        AVG(EXTRACT(EPOCH FROM (received_at - (collected_at AT TIME ZONE 'Europe/Berlin'))) / 60.0)::numeric,
        1
    ) AS avg_diff_min_tz_fixed,
    COUNT(*) FILTER (WHERE received_at < (collected_at AT TIME ZONE 'Europe/Berlin')) AS received_before_collected_tz_fixed,
    COUNT(*) FILTER (WHERE received_at < (collected_at AT TIME ZONE 'UTC'))           AS received_before_collected_if_naive_utc
FROM bronze_observation.lab_report
WHERE collected_at IS NOT NULL AND received_at IS NOT NULL
GROUP BY sending_lab;


-- %% obs_all_vitals
-- WHY: Inspect all 12 vital-sign parameters in the EAV (Entity-Attribute-Value) table,
--      confirming status numbering (1=EDITABLE, 2=ACTIVE, 3=DISABLED — flipped vs clinical_db!)
--      and checking min/max ranges for implausible clinical outliers (e.g., HR=0 or Temp=99°C).
-- HOW: COALESCE(v.num_value, v.int_value::double precision) unifies decimal (type 3) and
--      integer (type 1) vital values into a single numeric expression (both cast to double).
SELECT
    p.name,
    p.loinc_code,
    p.value_type,                               -- 0=group (e.g. BP), 1=int, 2=bool, 3=decimal, 4=text
    p.default_unit,
    COUNT(v.id) AS n_total,
    COUNT(v.id) FILTER (WHERE v.status = 2) AS n_active,     -- 2 = ACTIVE in observation_db
    COUNT(v.id) FILTER (WHERE v.status = 1) AS n_editable,   -- 1 = EDITABLE (draft)
    COUNT(v.id) FILTER (WHERE v.status = 3) AS n_disabled,   -- 3 = DISABLED (replaced by correction)
    MIN(COALESCE(v.num_value, v.int_value::double precision)) FILTER (WHERE v.status = 2) AS min_val,
    MAX(COALESCE(v.num_value, v.int_value::double precision)) FILTER (WHERE v.status = 2) AS max_val
FROM bronze_observation.obs_parameter p
LEFT JOIN bronze_observation.obs_value v ON p.id = v.parameter_id
GROUP BY p.id, p.name, p.loinc_code, p.value_type, p.default_unit
ORDER BY p.name;

-- =====================================================================
-- SECTION 7: TARGETED DRILL-DOWN & REMAINING SANITY SWEEP
-- =====================================================================

-- %% dd_lab_outliers
-- WHY: In Section 6 we saw extreme lab values (e.g., Na=1438, K=43, Hb=160,
--      NT-proBNP=162547). Here we count EXACTLY how many final active rows
--      violate physiological bounds and inspect their min/max to see whether
--      they are systematic 10x decimal shifts vs. rare typos (Fix vs. Flag vs. Exclude).
-- HOW: CASE WHEN defines a boolean-style flag (1=outlier, 0=plausible) per analyte
--      using clinical physiological limits. FILTER counts only the flagged rows.
WITH active_labs AS (
    SELECT
        a.short_key,
        a.name,
        lrp.sending_lab,
        lr.unit_text,
        lr.numeric_value,
        -- Flag clearly impossible physiological values (unit-aware for Creatinine & CRP)
        CASE
            WHEN a.short_key = 'NA'     AND (lr.numeric_value < 100 OR lr.numeric_value > 180) THEN 1
            WHEN a.short_key = 'K'      AND (lr.numeric_value < 1.5 OR lr.numeric_value > 9.0) THEN 1
            WHEN a.short_key = 'HB'     AND (lr.numeric_value < 3.0 OR lr.numeric_value > 25.0) THEN 1
            WHEN a.short_key = 'GLU'    AND (lr.numeric_value < 20  OR lr.numeric_value > 800) THEN 1
            WHEN a.short_key = 'THRO'   AND (lr.numeric_value < 5   OR lr.numeric_value > 1500) THEN 1
            WHEN a.short_key = 'LEUK'   AND (lr.numeric_value < 0.2 OR lr.numeric_value > 100) THEN 1
            WHEN a.short_key = 'KREA'   AND lr.unit_text = 'mg/dl'  AND (lr.numeric_value < 0.2 OR lr.numeric_value > 15.0) THEN 1
            WHEN a.short_key = 'KREA'   AND lr.unit_text = 'µmol/l' AND (lr.numeric_value < 18  OR lr.numeric_value > 1326) THEN 1
            WHEN a.short_key IN ('NTBNP', 'PROBNP') AND lr.numeric_value > 35000 THEN 1
            ELSE 0
        END AS is_outlier
    FROM bronze_observation.lab_result lr
    JOIN bronze_observation.analyte    a   ON lr.analyte_id = a.id
    JOIN bronze_observation.lab_panel  lp  ON lr.panel_id   = lp.id
    JOIN bronze_observation.lab_report lrp ON lp.report_id  = lrp.id
    WHERE NOT lr.superseded             -- Ignore corrected-away rows
      AND lr.status = 2                 -- Final result only
      AND lrp.status = 2                -- Final report only
      AND lr.numeric_value IS NOT NULL  -- Text values like '>35000' audited separately
)
SELECT
    short_key,
    sending_lab,
    unit_text,
    COUNT(*)                                           AS n_active_numeric,
    COUNT(*) FILTER (WHERE is_outlier = 1)             AS n_outliers,
    ROUND(100.0 * COUNT(*) FILTER (WHERE is_outlier = 1) / NULLIF(COUNT(*), 0), 2) AS pct_outliers,
    MIN(numeric_value) FILTER (WHERE is_outlier = 1)   AS outlier_min,
    MAX(numeric_value) FILTER (WHERE is_outlier = 1)   AS outlier_max,
    -- Percentiles of the FULL distribution help spot whether median/p99 are healthy
    ROUND(PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY numeric_value)::numeric, 2) AS p50_median,
    ROUND(PERCENTILE_CONT(0.99) WITHIN GROUP (ORDER BY numeric_value)::numeric, 2) AS p99
FROM active_labs
GROUP BY short_key, sending_lab, unit_text
HAVING COUNT(*) FILTER (WHERE is_outlier = 1) > 0      -- Show only analytes that actually have outliers
ORDER BY n_outliers DESC, short_key;


-- %% dd_vital_outliers
-- WHY: Inspect impossible vital-sign measurements (Weight > 250 kg, Temp < 32 °C,
--      Pulse = 0) split by data source (1 = manual nurse entry vs. 2 = medical device)
--      to see whether manual entry (e.g., grams instead of kg, missing decimal point)
--      causes these anomalies.
WITH active_vitals AS (
    SELECT
        p.name,
        v.source,                                       -- 1=manual, 2=device
        COALESCE(v.num_value, v.int_value::double precision) AS val,
        CASE
            WHEN p.name = 'Körpergewicht' AND (v.num_value < 30 OR v.num_value > 250) THEN 1
            WHEN p.name = 'Temperatur'    AND (v.num_value < 32 OR v.num_value > 43)  THEN 1
            WHEN p.name = 'Puls'          AND (v.int_value < 20 OR v.int_value > 220) THEN 1
            WHEN p.name = 'Systolisch'    AND (v.int_value < 50 OR v.int_value > 260) THEN 1
            WHEN p.name = 'Diastolisch'   AND (v.int_value < 20 OR v.int_value > 160) THEN 1
            ELSE 0
        END AS is_outlier
    FROM bronze_observation.obs_value v
    JOIN bronze_observation.obs_parameter p ON v.parameter_id = p.id
    WHERE v.status = 2                                  -- 2 = ACTIVE in observation_db
      AND p.value_type IN (1, 3)                        -- Integer or decimal vitals only
)
SELECT
    name,
    source,
    COUNT(*)                                       AS n_active,
    COUNT(*) FILTER (WHERE is_outlier = 1)         AS n_outliers,
    MIN(val) FILTER (WHERE is_outlier = 1)         AS outlier_min,
    MAX(val) FILTER (WHERE is_outlier = 1)         AS outlier_max,
    STRING_AGG(ROUND(val::numeric, 1)::text, ', ' ORDER BY val)
        FILTER (WHERE is_outlier = 1)              AS all_outlier_values
FROM active_vitals
GROUP BY name, source
HAVING COUNT(*) FILTER (WHERE is_outlier = 1) > 0
ORDER BY name, source;


-- %% dd_unlinked_stays_fallback_test
-- WHY: Section 4 showed ~90 real stays (excluding drafts/cancellations) and 90 finance
--      cases missing from finance_case_stay. Here we TEST our proposed Part 1 fallback
--      join rule: match unlinked stays to unlinked finance cases using:
--        1) Resolved master_person_id (via person_merge)
--        2) Same hospital IK (registry org_unit_external_id = finance_case.hospital_ik)
--        3) Close timestamp (finance_case.created_at within +/- 48h of stay.admitted_at)
-- HOW: Two CTEs isolate the unlinked stays and unlinked finance cases, then LEFT JOIN
--      checks how many match uniquely (1:1) vs. remain unmatched.
WITH person_map AS (
    -- Map every raw person_id to its surviving master_person_id (1-hop, verified 0 chains)
    SELECT p.id AS raw_person_id, COALESCE(pm.target_person_id, p.id) AS master_person_id
    FROM bronze_registry.person p
    LEFT JOIN bronze_registry.person_merge pm ON p.id = pm.source_person_id
),
unlinked_stays AS (
    SELECT
        s.id AS stay_id,
        pm.master_person_id,
        ext.value AS hospital_ik,
        s.stay_type,
        s.status AS stay_status,
        (s.admitted_at AT TIME ZONE 'Europe/Berlin') AS admitted_utc
    FROM bronze_registry.stay s
    JOIN person_map pm ON s.person_id = pm.raw_person_id
    JOIN bronze_registry.org_unit_external_id ext
      ON s.clinic_unit_id = ext.unit_id AND ext.id_type = 1      -- 1 = Hospital IK
    LEFT JOIN bronze_finance.finance_case_stay fcs ON s.id = fcs.stay_id
    WHERE fcs.stay_id IS NULL                                    -- Missing from bridge table
      AND s.status NOT IN (1, 2, 6)                              -- Exclude drafts, planned, cancelled
),
unlinked_cases AS (
    SELECT
        fc.id AS finance_case_id,
        pm.master_person_id,
        fc.hospital_ik,
        fc.case_kind,
        fc.status AS case_status,
        fc.created_at AS created_utc
    FROM bronze_finance.finance_case fc
    JOIN person_map pm ON fc.person_id = pm.raw_person_id
    LEFT JOIN bronze_finance.finance_case_stay fcs ON fc.id = fcs.finance_case_id
    WHERE fcs.finance_case_id IS NULL                            -- Missing from bridge table
),
candidate_matches AS (
    SELECT
        us.stay_id,
        us.stay_type,
        uc.finance_case_id,
        uc.case_status,
        -- Time difference in hours between finance_case creation and stay admission
        ABS(EXTRACT(EPOCH FROM (uc.created_utc - us.admitted_utc)) / 3600.0) AS abs_diff_hours
    FROM unlinked_stays us
    LEFT JOIN unlinked_cases uc
           ON us.master_person_id = uc.master_person_id
          AND us.hospital_ik      = uc.hospital_ik
          AND ABS(EXTRACT(EPOCH FROM (uc.created_utc - us.admitted_utc)) / 3600.0) <= 48
)
SELECT
    stay_type,
    COUNT(DISTINCT stay_id)                                              AS n_unlinked_real_stays,
    COUNT(DISTINCT stay_id) FILTER (WHERE finance_case_id IS NOT NULL)   AS matched_by_fallback,
    COUNT(DISTINCT stay_id) FILTER (WHERE finance_case_id IS NULL)       AS still_unmatched,
    ROUND(MAX(abs_diff_hours)::numeric, 2)                               AS max_hour_gap
FROM candidate_matches
GROUP BY stay_type
ORDER BY stay_type;


-- %% dd_stays_multi_finance_cases
-- WHY: Section 4 found 25 stays linked to >1 finance_case in finance_case_stay.
--      Check what combination of finance_case statuses those pairs have (e.g., is it
--      always 1 cancelled 'status=4' case + 1 active 'status=2/3' case?).
WITH multi_stays AS (
    SELECT stay_id
    FROM bronze_finance.finance_case_stay
    GROUP BY stay_id
    HAVING COUNT(*) > 1
),
per_stay_pattern AS (
    SELECT
        ms.stay_id,
        COUNT(*) AS n_cases,
        -- Concatenate sorted status codes per stay, e.g., '3 | 4' (1 billed + 1 cancelled)
        STRING_AGG(fc.status::text, ' | ' ORDER BY fc.status) AS case_statuses,
        STRING_AGG(fc.case_kind::text, ' | ' ORDER BY fc.status) AS case_kinds
    FROM multi_stays ms
    JOIN bronze_finance.finance_case_stay fcs ON ms.stay_id = fcs.stay_id
    JOIN bronze_finance.finance_case fc       ON fcs.finance_case_id = fc.id
    GROUP BY ms.stay_id
)
SELECT
    n_cases,
    case_kinds,
    case_statuses,
    COUNT(*) AS n_stays
FROM per_stay_pattern
GROUP BY n_cases, case_kinds, case_statuses
ORDER BY n_stays DESC;


-- %% dd_duplicate_kvnr_details
-- WHY: Section 1 found 3 KVNR values shared across 6 active (non-merged) person rows.
--      Inspect their demographics and stay counts to see if these are missed duplicate
--      patients (e.g., marriage/name change or typo) or copy-paste KVNR entry errors.
WITH dup_kvnrs AS (
    SELECT pi.value AS kvnr
    FROM bronze_registry.person_identifier pi
    JOIN bronze_registry.person p ON pi.person_id = p.id
    WHERE pi.id_type = 1 AND NOT p.is_merged
    GROUP BY pi.value
    HAVING COUNT(DISTINCT pi.person_id) > 1
)
SELECT
    pi.value AS kvnr,
    p.id     AS person_id,
    pn.given_name,
    pn.family_name,
    pn.birth_name,
    p.birth_date::date AS birth_date,
    p.sex,
    COUNT(s.id) AS n_stays
FROM dup_kvnrs dk
JOIN bronze_registry.person_identifier pi ON dk.kvnr = pi.value AND pi.id_type = 1
JOIN bronze_registry.person p             ON pi.person_id = p.id AND NOT p.is_merged
LEFT JOIN bronze_registry.person_name pn  ON p.name_id = pn.id
LEFT JOIN bronze_registry.stay s          ON p.id = s.person_id
GROUP BY pi.value, p.id, pn.given_name, pn.family_name, pn.birth_name, p.birth_date, p.sex
ORDER BY pi.value, p.id;


-- %% dd_person_demographics_sweep
-- WHY: Sanity sweep of previously unchecked person demographic fields:
--      Check missing/extreme ages (pediatric <18 or >110), sex code distribution,
--      and deceased_at vs. is_deceased consistency.
SELECT
    COUNT(*)                                                                                   AS total_active_persons,
    COUNT(*) FILTER (WHERE birth_date IS NULL)                                                 AS missing_birth_date,
    MIN(EXTRACT(YEAR FROM AGE(TIMESTAMP '2026-10-01', birth_date)))::int                       AS min_age_at_snapshot,
    MAX(EXTRACT(YEAR FROM AGE(TIMESTAMP '2026-10-01', birth_date)))::int                       AS max_age_at_snapshot,
    COUNT(*) FILTER (WHERE EXTRACT(YEAR FROM AGE(TIMESTAMP '2026-10-01', birth_date)) < 18)    AS under_18_pediatric,
    COUNT(*) FILTER (WHERE EXTRACT(YEAR FROM AGE(TIMESTAMP '2026-10-01', birth_date)) > 110)   AS over_110_implausible,
    COUNT(*) FILTER (WHERE sex NOT IN (1, 2, 3))                                               AS non_standard_or_missing_sex,
    COUNT(*) FILTER (WHERE is_deceased AND deceased_at IS NULL)                                AS deceased_missing_date,
    COUNT(*) FILTER (WHERE NOT is_deceased AND deceased_at IS NOT NULL)                        AS alive_with_deceased_date
FROM bronze_registry.person
WHERE NOT is_merged;


-- %% dd_unchecked_tables_sweep
-- WHY: Quick final sweep of the remaining bronze tables (stay_unit_movement,
--      coverage/coverage_assignment, medication_admin, allergy) so no silent bug
--      hides outside the tables we already inspected.
SELECT
    -- 1. Closed inpatient stays whose ward/dept movement was never closed (valid_until IS NULL)
    (SELECT COUNT(*)
     FROM bronze_registry.stay_unit_movement m
     JOIN bronze_registry.stay s ON m.stay_id = s.id
     WHERE s.status IN (4, 5) AND m.valid_until IS NULL)              AS closed_stay_open_movement,

    -- 2. Movements where valid_until < valid_from (negative duration)
    (SELECT COUNT(*)
     FROM bronze_registry.stay_unit_movement
     WHERE valid_until < valid_from)                                  AS movement_end_before_start,

    -- 3. Finance cases linked to a deactivated (soft-deleted) insurance coverage
    (SELECT COUNT(*)
     FROM bronze_finance.coverage_assignment ca
     JOIN bronze_finance.coverage c ON ca.coverage_id = c.id
     WHERE c.deactivated)                                             AS case_assigned_deactivated_coverage,

    -- 4. Medication admins marked 'verabreicht' (status=4) but missing given_at or <=0 dose
    (SELECT COUNT(*)
     FROM bronze_clinical.medication_admin
     WHERE status = 4 AND (given_at IS NULL OR dose_value <= 0))      AS med_admin_given_invalid,

    -- 5. Allergies marked refuted (verification=3) or inactive/aborted (activation_status IN 4,5)
    (SELECT COUNT(*)
     FROM bronze_clinical.allergy
     WHERE verification = 3 OR activation_status IN (4, 5))           AS inactive_or_refuted_allergies;


