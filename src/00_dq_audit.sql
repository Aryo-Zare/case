-- =====================================================================
-- Phase 1: Automated Data Quality Audit across all 4 Bronze Schemas
-- Each block is delimited by "-- %% <block_name>" for Spyder execution
-- =====================================================================

-- %% person_merge_consistency
SELECT
    p.is_merged,
    COUNT(*) AS n_persons,
    COUNT(pm.source_person_id) AS in_person_merge_as_source,
    COUNT(pm2.target_person_id) AS in_person_merge_as_target
FROM bronze_registry.person p
LEFT JOIN bronze_registry.person_merge pm ON p.id = pm.source_person_id
LEFT JOIN (SELECT DISTINCT target_person_id FROM bronze_registry.person_merge) pm2
       ON p.id = pm2.target_person_id
GROUP BY p.is_merged;

-- %% person_chained_merges
SELECT m1.source_person_id, m1.target_person_id AS hop1_target, m2.target_person_id AS hop2_target
FROM bronze_registry.person_merge m1
JOIN bronze_registry.person_merge m2 ON m1.target_person_id = m2.source_person_id;

-- %% person_cross_db_orphans
WITH all_refs AS (
    SELECT 'registry.stay' AS tbl, person_id FROM bronze_registry.stay
    UNION ALL SELECT 'clinical.condition_entry', person_id FROM bronze_clinical.condition_entry
    UNION ALL SELECT 'clinical.surgery', person_id FROM bronze_clinical.surgery
    UNION ALL SELECT 'clinical.medication_order', person_id FROM bronze_clinical.medication_order
    UNION ALL SELECT 'clinical.medication_admin', person_id FROM bronze_clinical.medication_admin
    UNION ALL SELECT 'clinical.allergy', person_id FROM bronze_clinical.allergy
    UNION ALL SELECT 'obs.obs_value', person_id FROM bronze_observation.obs_value
    UNION ALL SELECT 'obs.lab_report', person_id FROM bronze_observation.lab_report
    UNION ALL SELECT 'finance.finance_case', person_id FROM bronze_finance.finance_case
    UNION ALL SELECT 'finance.coverage', person_id FROM bronze_finance.coverage
)
SELECT
    r.tbl,
    COUNT(*) AS total_rows,
    COUNT(*) FILTER (WHERE pm.source_person_id IS NOT NULL) AS points_to_merged_source,
    COUNT(*) FILTER (WHERE p.id IS NULL) AS unknown_person_id
FROM all_refs r
LEFT JOIN bronze_registry.person p ON r.person_id = p.id
LEFT JOIN bronze_registry.person_merge pm ON r.person_id = pm.source_person_id
GROUP BY r.tbl
ORDER BY r.tbl;

-- %% person_duplicate_identifiers
SELECT pi.id_type, COUNT(*) AS n_duplicated_values, SUM(cnt) AS total_person_rows
FROM (
    SELECT pi.id_type, pi.value, COUNT(DISTINCT pi.person_id) AS cnt
    FROM bronze_registry.person_identifier pi
    JOIN bronze_registry.person p ON pi.person_id = p.id
    WHERE NOT p.is_merged
    GROUP BY pi.id_type, pi.value
    HAVING COUNT(DISTINCT pi.person_id) > 1
) pi
GROUP BY pi.id_type;

-- %% person_unmerged_name_dob_dups
SELECT COUNT(*) AS n_dup_groups, SUM(cnt) AS total_persons_in_groups
FROM (
    SELECT pn.given_name, pn.family_name, p.birth_date, COUNT(*) AS cnt
    FROM bronze_registry.person p
    JOIN bronze_registry.person_name pn ON p.name_id = pn.id
    WHERE NOT p.is_merged
    GROUP BY pn.given_name, pn.family_name, p.birth_date
    HAVING COUNT(*) > 1
) d;

-- %% org_unit_summary
SELECT unit_type, is_deleted, COUNT(*) AS n_units, COUNT(bed_count) AS has_bed_count
FROM bronze_registry.org_unit
GROUP BY unit_type, is_deleted
ORDER BY unit_type, is_deleted;

-- %% org_multi_parent_wards
SELECT ou.unit_type, ou.name, COUNT(op.parent_unit_id) AS n_parents,
       STRING_AGG(p.name, ' | ' ORDER BY p.name) AS parent_names
FROM bronze_registry.org_unit_parent op
JOIN bronze_registry.org_unit ou ON op.unit_id = ou.id
JOIN bronze_registry.org_unit p ON op.parent_unit_id = p.id
GROUP BY ou.id, ou.unit_type, ou.name
HAVING COUNT(op.parent_unit_id) > 1;

-- %% stay_movement_counts
WITH mv AS (
    SELECT s.id AS stay_id,
           COUNT(m.id) AS n_movements,
           COUNT(DISTINCT m.department_unit_id) AS n_depts
    FROM bronze_registry.stay s
    LEFT JOIN bronze_registry.stay_unit_movement m ON s.id = m.stay_id
    GROUP BY s.id
)
SELECT n_movements, n_depts, COUNT(*) AS n_stays
FROM mv
GROUP BY n_movements, n_depts
ORDER BY n_movements, n_depts;

-- %% stay_type_status
SELECT stay_type, status, COUNT(*) AS n_stays,
       COUNT(admitted_at) AS has_admitted,
       COUNT(discharged_at) AS has_discharged
FROM bronze_registry.stay
GROUP BY stay_type, status
ORDER BY stay_type, status;

-- %% stay_date_anomalies
SELECT
    COUNT(*) FILTER (WHERE discharged_at < admitted_at) AS discharged_before_admitted,
    COUNT(*) FILTER (WHERE admitted_at > TIMESTAMP '2026-10-01 06:00:00') AS admitted_after_snapshot,
    COUNT(*) FILTER (WHERE discharged_at > TIMESTAMP '2026-10-01 06:00:00') AS discharged_after_snapshot,
    COUNT(*) FILTER (WHERE status IN (4, 5) AND discharged_at IS NULL) AS closed_stay_missing_discharge,
    COUNT(*) FILTER (WHERE status = 3 AND discharged_at IS NOT NULL) AS active_stay_has_discharge,
    COUNT(*) FILTER (WHERE discharged_at >= TIMESTAMP '2026-09-01 06:00:00' AND status IN (4, 5)) AS discharged_in_last_30d
FROM bronze_registry.stay;

-- %% stay_mortality_consistency
SELECT s.discharge_reason, p.is_deceased, COUNT(*) AS n_stays
FROM bronze_registry.stay s
JOIN bronze_registry.person p ON s.person_id = p.id
GROUP BY s.discharge_reason, p.is_deceased
ORDER BY n_stays DESC;

-- %% stay_date_range
SELECT MIN(admitted_at) AS min_adm, MAX(admitted_at) AS max_adm,
       MIN(discharged_at) AS min_dis, MAX(discharged_at) AS max_dis
FROM bronze_registry.stay;

-- %% finance_case_status
SELECT case_kind, status, COUNT(*) AS n_cases
FROM bronze_finance.finance_case
GROUP BY case_kind, status
ORDER BY case_kind, status;

-- %% finance_bridge_coverage
SELECT
    (SELECT COUNT(*) FROM bronze_registry.stay) AS total_stays,
    (SELECT COUNT(DISTINCT stay_id) FROM bronze_finance.finance_case_stay) AS stays_in_bridge,
    (SELECT COUNT(*) FROM bronze_finance.finance_case) AS total_finance_cases,
    (SELECT COUNT(DISTINCT finance_case_id) FROM bronze_finance.finance_case_stay) AS cases_in_bridge,
    (SELECT COUNT(*) FROM (
        SELECT finance_case_id FROM bronze_finance.finance_case_stay
        GROUP BY finance_case_id HAVING COUNT(*) > 1
    ) x) AS cases_with_multiple_stays_fzf,
    (SELECT COUNT(*) FROM (
        SELECT stay_id FROM bronze_finance.finance_case_stay
        GROUP BY stay_id HAVING COUNT(*) > 1
    ) y) AS stays_with_multiple_cases,
    (SELECT COUNT(*) FROM bronze_finance.finance_case_stay fcs
     LEFT JOIN bronze_registry.stay s ON fcs.stay_id = s.id
     WHERE s.id IS NULL) AS bridge_orphan_stay_ids;

-- %% finance_unlinked_stays
SELECT s.stay_type, s.status, COUNT(*) AS n_unlinked_stays
FROM bronze_registry.stay s
LEFT JOIN bronze_finance.finance_case_stay fcs ON s.id = fcs.stay_id
WHERE fcs.stay_id IS NULL
GROUP BY s.stay_type, s.status
ORDER BY n_unlinked_stays DESC;

-- %% finance_drg_multiplicity
WITH g AS (
    SELECT fc.id, fc.case_kind, fc.status,
           COUNT(d.id) AS total_drg_rows,
           COUNT(d.id) FILTER (WHERE d.is_current) AS current_drg_rows
    FROM bronze_finance.finance_case fc
    LEFT JOIN bronze_finance.drg_grouping d ON fc.id = d.finance_case_id
    GROUP BY fc.id, fc.case_kind, fc.status
)
SELECT case_kind, status, total_drg_rows, current_drg_rows, COUNT(*) AS n_cases
FROM g
GROUP BY case_kind, status, total_drg_rows, current_drg_rows
ORDER BY case_kind, status, total_drg_rows, current_drg_rows;

-- %% finance_drg_sanity
SELECT
    EXTRACT(YEAR FROM d.grouped_at)::int AS grouped_year,
    COUNT(*) AS n_current_drgs,
    COUNT(*) FILTER (WHERE d.effective_weight <= 0 OR d.effective_weight IS NULL) AS bad_weight,
    COUNT(*) FILTER (WHERE d.mean_los <= 0 OR d.mean_los IS NULL) AS bad_mean_los,
    COUNT(*) FILTER (WHERE d.los_days < 0 OR d.los_days IS NULL) AS bad_los_days,
    ROUND(MIN(d.revenue_eur / NULLIF(d.effective_weight, 0)), 2) AS min_implied_bfw,
    ROUND(MAX(d.revenue_eur / NULLIF(d.effective_weight, 0)), 2) AS max_implied_bfw
FROM bronze_finance.drg_grouping d
WHERE d.is_current
GROUP BY EXTRACT(YEAR FROM d.grouped_at)::int
ORDER BY grouped_year;

-- %% finance_duplicate_insurer_ik
SELECT ik_number, COUNT(*) AS n_insurers, STRING_AGG(name, ' | ') AS names
FROM bronze_finance.insurer
GROUP BY ik_number
HAVING COUNT(*) > 1 OR ik_number IS NULL;

-- %% clinical_condition_versioning
SELECT version_status, revision_status, is_deleted, COUNT(*) AS n_rows
FROM bronze_clinical.condition_entry
GROUP BY version_status, revision_status, is_deleted
ORDER BY n_rows DESC;

-- %% clinical_hf_i50
SELECT
    (ce.version_status = 0 AND ce.revision_status = 1 AND NOT ce.is_deleted) AS is_active_entry,
    cd.certainty,
    cc.code,
    COUNT(*) AS n_rows,
    COUNT(DISTINCT ce.stay_id) AS n_stays,
    COUNT(DISTINCT ce.person_id) AS n_raw_persons
FROM bronze_clinical.condition_entry ce
JOIN bronze_clinical.condition_detail cd ON ce.detail_id = cd.id
JOIN bronze_clinical.condition_code cc ON cd.id = cc.detail_id
WHERE cc.code_system = 2 AND cc.code LIKE 'I50%'
GROUP BY 1, 2, 3
ORDER BY 1 DESC, 2, 3;

-- %% finance_hf_i50
SELECT diag_type, certainty, icd_code,
       COUNT(*) AS n_rows,
       COUNT(DISTINCT finance_case_id) AS n_cases
FROM bronze_finance.coded_diagnosis
WHERE icd_code LIKE 'I50%'
GROUP BY diag_type, certainty, icd_code
ORDER BY diag_type, certainty, icd_code;

-- %% clinical_surgery_laterality_swap
SELECT s.laterality AS surgery_lat_1L_2R,
       cp.laterality AS coded_proc_lat_1R_2L,
       COUNT(*) AS n_linked
FROM bronze_finance.coded_procedure cp
JOIN bronze_clinical.surgery s ON cp.surgery_id = s.id
GROUP BY s.laterality, cp.laterality
ORDER BY n_linked DESC;

-- %% clinical_surgery_status
SELECT status, start_documented, COUNT(*) AS n_surgeries,
       COUNT(*) FILTER (WHERE end_time < start_time) AS end_before_start
FROM bronze_clinical.surgery
GROUP BY status, start_documented
ORDER BY status, start_documented;

-- %% obs_all_analytes
SELECT
    a.short_key,
    a.name,
    a.loinc_code,
    lrp.sending_lab,
    lr.unit_text,
    COUNT(*) AS n_total,
    COUNT(*) FILTER (WHERE NOT lr.superseded AND lr.status = 2 AND lrp.status = 2) AS n_final_active,
    COUNT(lr.numeric_value) AS n_numeric,
    COUNT(lr.text_value) AS n_text,
    MIN(lr.numeric_value) AS min_num,
    MAX(lr.numeric_value) AS max_num,
    STRING_AGG(DISTINCT lr.text_value, ', ') FILTER (WHERE lr.text_value IS NOT NULL) AS sample_text_vals
FROM bronze_observation.analyte a
LEFT JOIN bronze_observation.lab_result lr ON a.id = lr.analyte_id
LEFT JOIN bronze_observation.lab_panel lp ON lr.panel_id = lp.id
LEFT JOIN bronze_observation.lab_report lrp ON lp.report_id = lrp.id
GROUP BY a.id, a.short_key, a.name, a.loinc_code, lrp.sending_lab, lr.unit_text
ORDER BY a.name, lrp.sending_lab, lr.unit_text;

-- %% obs_lab_report_linkage
SELECT lrp.status,
       COUNT(*) AS n_reports,
       COUNT(*) FILTER (WHERE lrp.finance_case_id IS NULL) AS missing_fc_id,
       COUNT(*) FILTER (WHERE lrp.finance_case_id IS NOT NULL AND fc.id IS NULL) AS orphan_fc_id
FROM bronze_observation.lab_report lrp
LEFT JOIN bronze_finance.finance_case fc ON lrp.finance_case_id = fc.id
GROUP BY lrp.status
ORDER BY lrp.status;

-- %% obs_lab_result_flags
SELECT status, superseded, COUNT(*) AS n_results
FROM bronze_observation.lab_result
GROUP BY status, superseded
ORDER BY status, superseded;

-- %% obs_lab_timezone_check
SELECT
    sending_lab,
    COUNT(*) AS n_reports,
    ROUND(AVG(EXTRACT(EPOCH FROM (received_at - (collected_at AT TIME ZONE 'Europe/Berlin'))) / 60.0)::numeric, 1) AS avg_diff_min_tz_fixed,
    COUNT(*) FILTER (WHERE received_at < (collected_at AT TIME ZONE 'Europe/Berlin')) AS received_before_collected_tz_fixed,
    COUNT(*) FILTER (WHERE received_at < (collected_at AT TIME ZONE 'UTC')) AS received_before_collected_if_naive_utc
FROM bronze_observation.lab_report
WHERE collected_at IS NOT NULL AND received_at IS NOT NULL
GROUP BY sending_lab;

-- %% obs_all_vitals
SELECT
    p.name,
    p.loinc_code,
    p.value_type,
    p.default_unit,
    COUNT(v.id) AS n_total,
    COUNT(v.id) FILTER (WHERE v.status = 2) AS n_active,
    COUNT(v.id) FILTER (WHERE v.status = 1) AS n_editable,
    COUNT(v.id) FILTER (WHERE v.status = 3) AS n_disabled,
    MIN(COALESCE(v.num_value, v.int_value::double precision)) FILTER (WHERE v.status = 2) AS min_val,
    MAX(COALESCE(v.num_value, v.int_value::double precision)) FILTER (WHERE v.status = 2) AS max_val
FROM bronze_observation.obs_parameter p
LEFT JOIN bronze_observation.obs_value v ON p.id = v.parameter_id
GROUP BY p.id, p.name, p.loinc_code, p.value_type, p.default_unit
ORDER BY p.name;
