# Technical & Methodological Report — Klinikgruppe Nordstadt Analytical Data Platform

**Scope:** End-to-End Clinical Data Integration, Data Quality Governance, BI Monthly Reporting, Heart Failure Outcomes Research & Pseudonymized FHIR R4 Export (Avelios Medical Case Study — Parts 1–5)  
**Database & Runtime:** PostgreSQL 19 · Python 3.11+ (SQLAlchemy, Pandas, Statsmodels, Matplotlib, Plotly, Streamlit) · OpenJDK 21 + HL7 FHIR Validator CLI v7.0.10 (`de.basisprofil.r4#1.5.4`)  
**Data Snapshot Cutoff:** `2026-10-01 06:00 Europe/Berlin` (`2025-01-01` through `2026-09-30`)

---

## Summary

This companion report documents all architectural, governance, statistical, and regulatory decisions underlying the **Klinikgruppe Nordstadt** analytical platform, directly answering every conceptual and methodological question across Parts 1–5 of the case brief.

* **Part 1 — Data Integration:** All 37 raw tables across four isolated Avelios microservices (`registry_db`, `clinical_db`, `observation_db`, `finance_db`) are integrated into **10 governed `silver.*` tables** with explicit primary keys and a dual-*"Fall"* architecture separating **billing-case grain** (BI Controlling) from **physical-stay grain** (Clinical Research & FHIR R4).
* **Part 2 — Data Quality:** A 28-query automated SQL audit uncovered **12 concrete data-quality defects** across identity resolution, stay-case linkage, coding, lab units/timezones, vital signs, and censoring. Every issue is logged below with exact counts, KPI/research impact, and a transparent **Fix / Flag / Exclude** decision.
* **Part 3 — BI Standard-Monatsbericht:** `gold.v_monthly_bi_kpis` serves **6 additive controlling KPIs** across `2,274` coded/billed inpatient DRG cases (`2,273` linked to discharge month & department; `1` unlinked documented transparently), revealing that Stadtkrankenhaus Birkenfeld's elevated VWD-Index (`1.206`) and CMI (`1.127`) are heavily driven by Geriatrie specialty mix rather than uniform inefficiency.
* **Part 4 — Heart Failure & Admission NT-proBNP:** After rescuing **102 stays (21.3%)** from *MVZ Labor Hafen* via Silver lab harmonization, admission NT-proBNP (`n = 479` stays, `427` patients) independently predicts both **Length of Stay** (**`+16.5%` [95% CI `+12.3%` to `+20.8%`]** per 2× doubling, $p < 0.001$) and **30-day all-cause readmission** (`n = 433` eligible, `42` events; **`OR = 1.80` [95% CI `1.16` to `2.80`]**, $p = 0.009$, unadjusted `AUC = 0.747`, Youden cutoff `>= 4,287 pg/mL`). Both findings hold across all **7 sensitivity specifications**.
* **Part 5 — FHIR R4 Research Export:** The 479-stay Heart Failure cohort is exported as **60,524 pseudonymized FHIR R4 resources** across all **5 mandatory + 3 optional** resource types (Bulk Data NDJSON + 63-resource 1-patient `Bundle`), using deterministic HMAC-SHA256 pseudonyms, patient-consistent `±30d` date-shifting, and strict *Treuhandstelle* key separation. Validation passes with **0 missing fields, 0 broken references, 0 PII leaks**, and **`Success: 0 errors`** in the official HL7 FHIR Validator (`4.0.1` + `de.basisprofil.r4#1.5.4`).

---

## Part 1: Data Integration, Cross-DB Linking & Dual-"Fall" Target Model

### 1.1 How Persons, Stays & Billing Cases Are Linked Across Microservices

Avelios's four microservice schemas carry physical foreign keys *only inside* each database (`bronze_registry`, `bronze_clinical`, `bronze_observation`, `bronze_finance`), with **zero cross-database foreign-key enforcement**. Naive joins on raw IDs lose patients, duplicate revenue, or drop lab values. Our Silver layer resolves four broken cross-DB key seams deterministically:

| Cross-DB Seam | Why Raw Keys Are Insufficient | Deterministic Solution in Silver | Measured Result |
| :--- | :--- | :--- | :--- |
| **1. Patient Identity (`person_id`)** | `56` patients were merged in `registry_db`, leaving **`2,067` stale pre-merge `person_id` references** across 9 tables in clinical, observation, and finance DBs. Additionally, **`3` duplicate patient pairs (`6` rows)** share identical KVNR + DOB with surname typos (`Wagner`, `Baumann/Baumannn`, `Haas/Haass`). | Build **`silver.person_id_map`** (2-step resolution: apply 56 official `person_merge` targets [0 chained merges], then collapse exact KVNR+DOB pairs onto the earliest active `master_person_id`). Every downstream Silver table joins through this map. | `2,044` raw rows → **`1,985` unique master patients**; **`0`** orphan `person_id`s across all 4 DBs. |
| **2. Stay ↔ Billing Case (`stay_id` ↔ `finance_case_id`)** | `bronze_finance.finance_case_stay` is missing links for **`90` real stays** (`65` inpatient, `20` pre/post-inpatient, `5` day-clinic), mixes `26` cancelled (*Storno*) cases with active cases (`25` stays have both a billed and a cancelled case), and collapses `11` *Fallzusammenführungen* (2 stays → 1 DRG case). | Build **`silver.bridge_stay_finance_case`**: union official interface links with a strict 1:1 temporal fallback matching `(master_person_id + hospital_ik + |stay.admitted_at - case.created_at| <= 48h)`. Track `link_source`, `fallback_diff_hours`, `is_cancelled_case`, and `is_fallzusammenfuehrung`. | Rescued **`89 / 90` unlinked stays** (`64 / 65` inpatient; **`63` BI DRG cases**), max observed timestamp gap = **`0.65 hours`**. Only `1` billed case has no stay. |
| **3. Lab Reports → Physical Stay** | `bronze_observation.lab_report` stores `finance_case_id` but **no `stay_id`**. Joining directly via `finance_case_stay` fans out labs on the `11` *Fallzusammenführung* cases and misses unlinked stays. | Resolve `lab_report.id` → single `stay_id` via `silver.bridge_stay_finance_case`: exact 1:1 for single-stay cases, or timestamp-window match (`collected_at_utc` within `[admitted - 24h, discharged + 24h]`, fallback to nearest stay) for FZF cases. | **100%** of Heart Failure lab reports mapped cleanly to their exact physical stay with zero fan-out. |
| **4. Organization Hierarchy & Wards** | Two interdisciplinary IMC wards (`IMC KNM`, `IMC KAH`) have **2 parent departments** (`Innere Medizin` & `Kardiologie`) in `org_unit_parent`, causing silent row duplication if joins traverse ward → department blindly. | Materialize **`silver.dim_org_department`** at **Fachabteilung grain (`unit_type = 3`, `21` rows)** with hospital IK and §301 department code; attribute stays via direct department movements (`stay_unit_movement`), never via multi-parent wards. | **0%** fan-out on hospital/department rollups. |

---

### 1.2 Definition of "Fall" — Dual-Grain Architecture by Use Case

In German hospital analytics, **"Fall" is ambiguous** because clinical care and G-DRG billing operate on different grains. Modeling both grains explicitly in Silver and connecting them through `silver.bridge_stay_finance_case` prevents KPI distortion:

| Dimension | View A: Physical Stay (*Aufenthalt*) | View B: Billing Case (*Abrechnungsfall*) |
| :--- | :--- | :--- |
| **Canonical Table & PK** | `silver.fact_stay` (`PK: stay_id`, `2,990` total / `2,469` completed inpatient) | `silver.fact_finance_case` (`PK: finance_case_id`, `2,904` raw / `2,274` coded or billed inpatient DRG) |
| **Used For** | **Part 4 (Heart Failure Research)** & **Part 5 (FHIR R4 `Encounter`)** | **Part 3 (BI Standard-Monatsbericht)** |
| **Exact Definition** | 1 row = 1 physical hospital admission-to-discharge episode of a `master_person_id`. | 1 row = 1 active inpatient G-DRG billing case (`case_kind = 1`, `status IN (2, 3)`, `is_current = true` DRG). |
| **Handling *Fallzusammenführung* (`n = 11`)** | **Keep BOTH stays separate** — otherwise a readmission merged into the prior DRG case would silently vanish from 30-day readmission counts! | **Count ONCE** — G-DRG effective weight (CMI), DRG LOS, mVWD, and € revenue exist strictly once per merged billing case. |
| **Handling *Storno* (`n = 26` cases)** | Unaffected (stay still occurred clinically). | **Excluded** (`status = 4` filtered via `is_cancelled_case`), preventing double-counting on the `25` re-billed stays. |
| **Time & Department Anchor** | Exact UTC `admitted_at_utc` & `discharged_at_utc` (needed for 0–24h NT-proBNP window & 30d right-censoring). | Final stay's **discharge month (*Entlassungsmonat*)** and **discharging department (*entlassende Fachabteilung*)** per §301 controlling convention. |

---

### 1.3 Analytical Target Model (Medallion Schema: Tables, Grain & Keys)

Visual schematics are provided in `outputs/figures/erd_02_silver_gold_target_model.svg` (Silver → Gold ERD), `erd_03_dual_fall_grain_bridge.svg` (MPI & Dual-*"Fall"* bridge), and `erd_04_bronze_to_gold_lineage.svg` (37 Bronze → 10 Silver → Gold lineage).

| Layer | Table / View | Grain (1 Row =) | Primary Key | Key Foreign / Join Keys | Primary Purpose |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Silver (Core)** | `silver.person_id_map` | 1 raw `registry.person.id` (`2,044`) | `raw_person_id` | `master_person_id` | MPI bridge resolving 56 merges + 3 KVNR duplicates |
| **Silver (Core)** | `silver.dim_person` | 1 master patient (`1,985`) | `master_person_id` | — | Golden patient demographics, reconciled death flag, age DQ flag |
| **Silver (Core)** | `silver.dim_org_department` | 1 *Fachabteilung* (`21`) | `department_unit_id` | `clinic_unit_id`, `hospital_ik` | Clean org tree (clinic → division → department) with §301 code |
| **Silver (Core)** | `silver.fact_stay` | 1 physical stay (`2,990`) | `stay_id` | `master_person_id`, `discharge_dept_unit_id` | Clinical *"Fall"*, exact UTC LOS, death (`079`), 30d right-censoring |
| **Silver (Core)** | `silver.fact_finance_case` | 1 billing case (`2,904`) | `finance_case_id` | `master_person_id`, `clinic_unit_id`, `insurer_id` | Billing *"Fall"*, current DRG weight/mVWD/revenue, payer/IK |
| **Silver (Core)** | `silver.bridge_stay_finance_case` | 1 `(stay, case)` link (`M:N`) | `(stay_id, finance_case_id)` | `stay_id`, `finance_case_id` | Unifies interface links + 89 fallback links; flags FZF & Storno |
| **Silver (Clinical)** | `silver.fact_diagnosis` | 1 coded diagnosis row | `(source_system, source_record_id, code_order)` | `master_person_id`, `stay_id`, `finance_case_id` | Unified clinical + §301 ICD-10-GM (dots fixed, G/V/A/Z standardized) |
| **Silver (Clinical)** | `silver.fact_procedure` | 1 coded OPS procedure | `procedure_id` | `master_person_id`, `stay_id`, `finance_case_id` | OPS procedures enriched with surgery times & reconciled L/R laterality |
| **Silver (Clinical)** | `silver.fact_vital` | 1 active vital measurement (`105,253`) | `obs_value_id` | `master_person_id`, `stay_id`, `parent_value_id` | Cleaned `status=2` vitals, decimal/unit repairs, valid LOINC + UCUM |
| **Silver (Clinical)** | `silver.fact_lab_result` | 1 final non-superseded lab (`~41,397`) | `lab_result_id` | `master_person_id`, `stay_id`, `finance_case_id` | Harmonized dual-lab LOINC/UCUM, preserved `>35000`/`<5`, UTC timestamps |
| **Gold (BI)** | `gold.fact_bi_inpatient_case` | 1 coded/billed inpatient DRG case (`2,274`) | `finance_case_id` | `clinic_unit_id`, `department_unit_id` | Case-level BI controlling foundation (1:1 billing grain) |
| **Gold (BI)** | `gold.v_monthly_bi_kpis` | 1 `month × hospital × dept` cell (`418`) | `(discharge_ym, clinic_unit_id, department_unit_id)` | — | Additive numerators/denominators + 6 BI KPIs |
| **Gold (Research)** | `gold.fact_hf_research_cohort` | 1 completed HF stay (`481` → `479` primary) | `stay_id` | `master_person_id`, `clinic_unit_id` | Admission/serial labs, vitals, comorbidities, LOS & 30d readmission |

---

## Part 2: Data Quality Audit, Decisions & Automated Production Checks

All 28 read-only profiling queries live in `sql/00_dq_audit.sql` and output `outputs/dq_audit_report.txt` and `outputs/dq_drilldown_report.txt`.

### 2.1 Complete 12-Item Data Quality Register

| # | Domain & Defect | Measured Count | Impact on BI / Research / FHIR | Decision | Rationale & Concrete Implementation |
| :-: | :--- | :--- | :--- | :---: | :--- |
| **1** | **Stale pre-merge `person_id`s** in downstream DBs | **`2,067` rows** across 9 tables (`1,119` vitals, `531` med admins, `109` conditions, `108` med orders, `66` lab reports, `61` coverages, `52` finance cases, `12` surgeries, `9` allergies) from `56` merges (`0` chains) | Splits longitudinal patient histories; breaks 30-day readmission linkage and leaks duplicate `Patient` resources in FHIR. | **FIX** | Remapped deterministically via `silver.person_id_map` in every Silver table. |
| **2** | **Unmerged duplicate patients** (identical KVNR + DOB, surname typos) | **`3` KVNR pairs (`6` person rows)**: `Wagner`, `Baumann/Baumannn`, `Haas/Haass` | Inflates unique patient counts and risks missing cross-stay readmissions for the same person. | **FIX** | Collapsed deterministically in `silver.person_id_map` onto the earliest active `master_person_id` (`resolution_source = 'kvnr_dedup'`). |
| **3** | **Missing `stay ↔ finance_case` links** in `finance_case_stay` | **`90` real stays** (`65` inpatient, `20` pre/post, `5` day-clinic); **`63` BI DRG cases** lacked discharge month & department | Drops 2.8% of hospital volume/revenue from monthly department reports and severs lab-to-stay linkage. | **FIX + FLAG** | Temporal fallback `(master_person_id + hospital_ik + |Δt| <= 48h)` rescued **`89/90` stays** (`64/65` inpatient, max gap **`0.65h`**); `link_source` flagged transparently. Remaining `1` unlinked billed case documented in BI footnote. |
| **4** | **Multiple DRG groupings & Storno/re-billed cases** | **`583` non-current DRG rows** (`2,857` total vs. `2,274` current); **`26` cancelled cases** (`status=4`); **`25` stays** with both billed + cancelled cases | Unfiltered joins double-count Fallzahl, Case Mix, and revenue by up to +25%. | **EXCLUDE + FLAG** | Filter `drg_grouping.is_current = true` and exclude `status = 4` (`is_cancelled_case`) from BI KPIs; preserve cancelled links in `bridge_stay_finance_case` for auditability. |
| **5** | **Multi-parent interdisciplinary wards** (`org_unit_parent`) | **`2` IMC wards** (`IMC KNM`, `IMC KAH`) each linked to `2` departments (`Innere Medizin` & `Kardiologie`) | Fan-out duplicates stays/revenue whenever org joins traverse ward → department. | **FIX** | Modeled `silver.dim_org_department` strictly at department grain (`unit_type = 3`) and attributed stays via direct department movements (`entlassende Fachabteilung`). |
| **6** | **Split lab catalogs, missing LOINC & mismatched units** (*MVZ Labor Hafen*) | **`404` final NT-proBNP** missing LOINC (**`102` HF stays / `21.3%`**); **`1,142` Creatinine** in `µmol/L` (vs. `mg/dL`, factor `÷88.4`) & missing LOINC; **`1,142` CRP** in `mg/dL` (vs. `mg/L`, factor `×10.0`) & missing LOINC | Querying by LOINC `33762-6` silently loses **all Klinik am Hafen HF stays** (21.3% selection bias); unharmonized creatinine makes eGFR off by ~88×. | **FIX + FLAG** | Canonical analyte mapping in `silver.fact_lab_result` backfills official LOINC (`33762-6`, `2160-0`, `1988-5`), converts units to canonical UCUM (`pg/mL`, `mg/dL`, `mg/L`), and sets `dq_loinc_backfilled` + `dq_unit_converted`. |
| **7** | **Superseded/preliminary labs & censored text ceilings** | **`88` superseded** results (incl. 10× HL7 outliers up to `162,547` NT-proBNP & `1,544` Glucose); **`27` preliminary** results; **`25` non-final** reports; **`4` `>35000` NT-proBNP** & **`1,415` `<5` CRP** text values | Keeping superseded rows corrupts regression slopes with 10× typos; casting numeric only drops the 4 sickest HF patients (`>35,000`). | **EXCLUDE / FIX + FLAG** | **Exclude** `superseded = true` and `status != 2` (leaves **0 lab outliers** in `dd_lab_outliers`). **Fix + Flag** text ceilings into `value_std` (`35000`, `5`) + `censor_operator` (`>`, `<`) + `is_censored`, exported natively via FHIR `valueQuantity.comparator`. |
| **8** | **Mixed lab timestamps** (Berlin local vs. UTC) | **`2,349 / 5,303` reports (`44.3%`)** show negative turnaround (`received_at < collected_at`) if `collected_at` is treated as UTC | Corrupts admission 0–24h NT-proBNP windows (shifts draws 1–2h before admission). | **FIX** | Explicitly localize naive `collected_at` via `AT TIME ZONE 'Europe/Berlin'` to `collected_at_utc` (**0** negative turnaround times; mean TAT = `105 min`). |
| **9** | **Clinical diagnosis revisions & malformed ICD strings** | **`1,094 / 7,170`** non-active/deleted `condition_entry` rows; **`~6.5%` (`383` rows)** malformed clinical ICDs (missing dots like `I5013` or trailing certainty like `I50.13 G`) | Exact ICD matching misses HF cases (`I5013`, `I50.14 G`) and emits invalid ICD-10-GM codes into FHIR `Condition`. | **EXCLUDE / FIX + FLAG** | **Exclude** `is_deleted` & `revision_status != 1`; **Fix** via regex normalization (`I5013 → I50.13`, strip trailing `G/V/A/Z`) while retaining `icd_code_raw` + `dq_icd_normalized`. |
| **10** | **Swapped laterality encodings** (clinical vs. finance) | **`429` linked procedures** (`216` L/R + `213` R/L) where `clinical.surgery` uses `1=L, 2=R` while `finance.coded_procedure` uses `1=R, 2=L` | Silent left/right clinical-side inversion across surgical reporting & FHIR `Procedure.bodySite`. | **FIX + FLAG** | Mapped each microservice's integer code using its own dictionary to canonical labels (`LEFT`/`RIGHT`/`BOTH`) and verified **`0` mismatches** (`dq_laterality_mismatch = false`). |
| **11** | **Vital-sign statuses, decimal/unit outliers & pseudo-LOINC** | **`383` non-active** rows (`380` disabled, `3` editable); **`12` weights** in grams (`58,424–86,242`); **`39` temps** shifted `÷10` (`3.6–3.9 °C`); **`20` HR `= 0 /min`**; **`7` pediatric weights** (`25.6–29.8 kg`); **`3,728` NRS pain** rows carrying fake LOINC `'VEIOS-NRS-01'` | Distorts vital averages (mean weight +300 kg), injects dead-sensor zeros, and fails FHIR LOINC validation. | **EXCLUDE / FIX / KEEP** | **Exclude** `status != 2`; **Fix + Flag** weight `>50,000` (`÷1000`), temp `3.0–4.5` (`×10`); **Exclude (NULL)** `HR = 0`; **Keep** pediatric weights (valid ages `>=12`); **Fix** LOINC regex (`^[0-9]+-[0-9]$`) so `'VEIOS-NRS-01'` moves to local CodeSystem. |
| **12** | **Demographics, mortality lag, duplicate insurer IK & boundary censoring** | **`3` stays** (`discharge_reason='079'`) with `person.is_deceased=False`; **`8` persons aged `>110`** (`4` in HF cohort, max `126`); **`1` duplicate insurer IK** (`102233404`); **`135` Sept 2026 discharges** (`31` in HF) right-censored `<30d`; **Sep 2026 billing lag** (`28.1%` billed); **Jan 2025 go-live truncation** (`73` cases) | Understates mortality, biases 30-day readmission downward if Sept 2026 is included, and distorts raw monthly trends. | **FIX / FLAG / EXCLUDE** | **Fix** `dim_person.is_deceased` (`dq_death_flag_reconciled`); **Flag** `dq_implausible_age` (tested in HF sensitivity #4, omitted from FHIR `birthDate`); **Exclude** Sept 2026 discharges & `15` deaths from 30d readmission denominator; **Flag** boundary months in BI dashboard toggle. |

---

### 2.2 Automated Production Monitoring Checks (Running Operations)

To catch regressions automatically during nightly/hourly Avelios ETL runs (e.g., via **dbt tests** or scheduled PostgreSQL assertions piped to Slack/PagerDuty):

| Automated Check | Layer / Table | Trigger Threshold | Severity & Operational Action |
| :--- | :--- | :--- | :--- |
| **Stale `person_id` & Duplicate KVNR Gate** | `bronze_*` → `silver.person_id_map` | Any unmapped `person_id > 0` OR new duplicate `(KVNR, DOB)` pairs | **ERROR** (block Silver publish) for unmapped IDs; **WARN** (ticket to MPI/admission desk) for new duplicate KVNRs. |
| **Stay ↔ Finance Bridge Coverage Monitor** | `silver.bridge_stay_finance_case` | Interface missing-link rate `> 1.0%` OR fallback `|Δt| > 24h` | **WARN** at `>1%`, **ERROR** at `>5%` — immediately flags broken HL7 ADT/billing interface queues. |
| **Unmapped Lab Analyte / LOINC / Unit Drift** | `bronze_observation.analyte` & `lab_result` | Any new `(sending_lab, short_key, unit_text)` tuple missing from canonical mapping OR `NULL` LOINC | **ERROR** (quarantine new lab feed before Gold Research) — prevents another *MVZ Labor Hafen* silent drop. |
| **Lab Timestamp & Superseded Ratio Check** | `silver.fact_lab_result` | Any `received_at_utc < collected_at_utc` (`> 0` rows) OR superseded rate `> 1.0%` | **ERROR** on negative TAT (catches DST/timezone regressions immediately); **WARN** on elevated superseded rate. |
| **Vital-Sign Physiological Plausibility & LOINC Regex** | `silver.fact_vital` | Any `clean_numeric_value` outside physiological bounds OR `raw_loinc_code !~ '^[0-9]+-[0-9]$'` | **WARN** + auto-flag `dq_vital_flag` (alerts biomedical device-interface team to decimal/gram shifts). |
| **DRG `is_current` Uniqueness & Billing Completion** | `gold.fact_bi_inpatient_case` | `COUNT(*) > 1` current DRG per `finance_case_id` OR billing rate `< 90%` for months older than `T - 45 days` | **ERROR** on duplicate current DRG (prevents revenue double-counting); **WARN** on delayed coding/billing backlogs. |
| **FHIR Export Zero-PII & Schema CI Gate** | `outputs/fhir/*.ndjson` | Any PII token match `> 0` OR broken reference `> 0` OR HL7 Validator `errors > 0` | **HARD BLOCK** — export cannot be released to FDZ unless all three checks return `0`. |

---

## Part 3: BI Standard-Monatsbericht & Complete KPI Specification

### 3.1 KPI Portfolio & Hospital Benchmark (`n = 2,274` DRG Cases)

`gold.v_monthly_bi_kpis` provides **6 additive KPIs** (3 mandatory: *Fallzahl*, *Verweildauer vs. mVWD*, *CMI*; 3 controlling extensions: *Erlös/Fall*, *Notfallquote*, *Abrechnungsquote*) served via `app/bi_monthly_report.py` (Streamlit), `outputs/figures/bi_monthly_report.html` (1-click offline HTML), and vector charts `bi_01`–`bi_03`.

| Hospital | Fallzahl | CMI | Mean LOS (d) | DRG mVWD (d) | VWD-Index | Erlös / Fall | Notfallquote | Abgerechnet |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Klinikum Nordstadt-Mitte (KNM)** | 887 | 1.081 | 7.08 | 6.55 | 1.081 | €4,909 | 65.4% | 96.5% |
| **Klinik am Hafen (KAH)** | 616 | 0.942 | 5.51 | 5.54 | **0.994** | €4,275 | 68.3% | 96.1% |
| **Kreisklinik Lindenau (KKL)** | 424 | 0.914 | 6.85 | 6.33 | 1.082 | €4,142 | 53.8% | 96.5% |
| **Stadtkrankenhaus Birkenfeld (SKB)** | 347 | **1.127** | 8.79 | 7.29 | **1.206** | **€5,114** | 68.9% | 96.5% |
| **Group Total (all `2,274` cases)** | **2,274** | **1.019** | **6.87** | **6.35** | **1.083** | **€4,625** *(€10.52M)* | **64.6%** | **96.4%** |

* **Fairness & Specialty-Mix Insight:** Comparing raw hospital totals makes Birkenfeld (`VWD-Index = 1.206`) appear inefficient. Stratifying by *Fachabteilung* (`bi_03_department_los_index`) shows Birkenfeld has a large **Geriatrie** share (`44` cases, `CMI = 2.356`, `Mean LOS = 24.93d`, `VWD-Index = 1.402`) and long **Innere Medizin** stays (`1.230`), whereas its surgical departments (`Allgemeine Chirurgie 0.932`, `Unfallchirurgie 1.014`) perform right on benchmark. Meanwhile, **Klinik am Hafen** has no Geriatrie department and beats DRG mVWD across surgery and obstetrics (`0.850–0.858`).
* **Boundary Caveats:** `2025-01` exhibits go-live discharge left-truncation (`73` cases, `CMI = 0.803` because long-stay admissions from Dec 2024 are absent); `2026-09` shows normal month-end billing lag (`28.1%` billed vs. `100%` in all prior months). The Streamlit prototype provides a one-click toggle to exclude both boundary months.

---

### 3.2 Complete KPI Specification — Case Mix Index (CMI)

| Specification Field | Exact Definition & Governance Rule |
| :--- | :--- |
| **KPI Name** | **Case Mix Index (CMI)** — average clinical/economic case severity per inpatient G-DRG billing case |
| **Business Definition** | Measures the average effective G-DRG cost weight (*effektives Relativgewicht*, incorporating short-stay *uGVD* deductions and long-stay *oGVD* surcharges) across all coded or billed inpatient cases discharged in a reporting period. A CMI of `1.000` equals the reference average case; higher values indicate more complex, resource-intensive patients. |
| **Mathematical Formula** | $$\text{CMI} = \frac{\text{Case Mix (CM)}}{\text{Fallzahl}} = \frac{\sum_{i=1}^{N} \text{effective\_weight}_i}{N}$$ <br> **Mandatory Additive Rollup Rule:** When aggregating across months, departments, or hospitals, **never** average pre-computed CMI ratios (`AVG(cmi)`). Always recompute from stored additive components: `SUM(sum_case_mix) / SUM(n_cases)`. |
| **Grain & Inclusion Criteria** | **1 row = 1 inpatient G-DRG billing case** (`gold.fact_bi_inpatient_case`): `case_kind = 1` (*vollstationär*), `case_status IN (2, 3)` (*kodiert* or *abgerechnet*), `has_current_drg = true` (`drg_grouping.is_current = true`). Excludes open cases (`status = 1`, `n = 17`), cancelled *Storno* cases (`status = 4`, `n = 26`), and outpatient cases (`case_kind = 3`, `n = 587`). |
| **Source Tables & Columns** | • `bronze_finance.drg_grouping.effective_weight` (filtered `is_current = true`) → `silver.fact_finance_case.effective_weight` <br> • `bronze_finance.finance_case` (`id`, `case_kind`, `status`, `hospital_ik`) <br> • `silver.bridge_stay_finance_case` (official + `63` rescued fallback links; `11` FZF deduplicated to `1` billing case) <br> • `silver.fact_stay` (`discharged_at_local` → `discharge_ym`, `discharge_dept_unit_id` → `silver.dim_org_department`) |
| **Time & Department Attribution** | • **Reporting Month:** Calendar discharge month (*Entlassungsmonat*) of the **final linked stay** (`TO_CHAR(discharged_at_local, 'YYYY-MM')`). <br> • **Department:** Discharging department (*entlassende Fachabteilung*, German §301 standard) of the final linked stay (`21` stays transferred between 2 departments). |
| **Key Pitfalls & How We Mitigate Them** | 1. **Averaging ratios (`AVG(cmi)`):** Overweights small departments (e.g., `Innere Medizin II`, `n = 19`). *Mitigation:* View stores `sum_case_mix` & `n_cases`; Python/Streamlit recomputes weighted CMI dynamically on every filter change. <br> 2. **Using `relative_weight` instead of `effective_weight`:** Ignores *uGVD*/*oGVD* outlier deductions/surcharges and diverges from actual DRG revenue (`effective_weight × Basisfallwert`, `€4,480` in 2025 / `€4,620` in 2026). *Mitigation:* Strictly use `effective_weight`. <br> 3. **Historical DRG & Storno fan-out:** `583` non-current DRGs and `26` Stornos inflate Fallzahl and distort CMI. *Mitigation:* Hard filters in `silver.fact_finance_case`. <br> 4. **Counting *Fallzusammenführung* stays twice:** Would halve effective weight per stay or double Case Mix. *Mitigation:* Billing-case grain (`finance_case_id` PK) counts all `11` FZF cases exactly once. <br> 5. **Missing interface links (`63` cases) & `1` orphan billed case:** Dropping unlinked stays biases site CMI. *Mitigation:* Fallback bridge recovers `63` cases; the `1` remaining case (`effective_weight = 1.084`) is preserved in total (`2,274`) and footnoted when filtering by month/department (`2,273`). <br> 6. **Boundary-month distortion:** Jan 2025 left-truncation artificially depresses CMI (`0.803`) because long, high-CMI stays admitted in late 2024 are missing. *Mitigation:* Annotated on `bi_02` and toggleable in Streamlit. |

---

## Part 4: Research — Admission NT-proBNP & Heart Failure Outcomes

Full reproducible code is in `sql/04_hf_cohort.sql`, `src/04a_hf_cohort_build.py`, and `src/04b_hf_analysis.py`; full statistical tables are logged in `outputs/hf_statistical_report.txt`.

### 4.1 Cohort, Index Stay, Exposure & Endpoint Definitions

* **Target Population & Cohort (`n = 481` → `479`):** All completed inpatient physical stays (`silver.fact_stay`, `stay_type = 1`, `status IN (4, 5)`) with a confirmed **ICD-10-GM Heart Failure diagnosis (`I50%`)** in either primary (`HD`, `n = 280`) or secondary (`ND`, `n = 201`) position (preferring §301 billing diagnosis, supplemented by normalized active clinical diagnosis). Exclusions: `1` stay missing NT-proBNP and `1` stay whose earliest NT-proBNP occurred `704.8 h` *before* admission → **Primary Cohort: `n = 479` stays across `427` unique patients** (`279` HD, `200` ND; `102` stays = `21.3%` rescued from *MVZ Labor Hafen*).
* **Index Stay Unit:** Primary analysis includes all qualifying HF stays per patient (mirroring real-world clinical risk at every HF admission) with **patient-clustered robust standard errors** (`master_person_id` clusters) to account for within-patient correlation; **Sensitivity #6** restricts strictly to each patient's **first (index) HF stay (`n = 426` / `388`)**.
* **Primary Exposure:** Earliest final **admission NT-proBNP (LOINC `33762-6`, `pg/mL`)** drawn within **0–24 hours of admission** (empirical range: `0.3–1.2 h`). Modeled both as **quartiles** (`Q1: 172–1,546`, `Q2: 1,546–2,967`, `Q3: 2,967–5,573`, `Q4: 5,573–35,000 pg/mL`) and continuously as **$\log_2(\text{NT-proBNP})$** so every 1-unit increment represents an interpretable **2× doubling**. The `4` right-censored `>35,000 pg/mL` stays are retained at `35,000` (exact rank in Spearman/quartiles; tested by exclusion in Sensitivity #5).
* **Primary Endpoints:**
  * **Outcome A — Length of Stay (`n = 479`):** Exact continuous stay duration `(discharged_at_utc - admitted_at_utc) / 24h` (median `11.67d`, IQR `7.54–18.22d`, right-skewed up to `83.2d`), modeled via $\ln(\text{LOS})$.
  * **Outcome B — 30-Day All-Cause Readmission (`n = 433` eligible):** Any subsequent inpatient admission of the same `master_person_id` (including still-active `status = 3` admissions) within `0–30 days` after discharge (`42` events, `9.7%`; `41/42` were HF-specific `9.5%`). **Explicit denominator exclusions:** `15` in-hospital deaths (`discharge_reason = '079'`, competing risk — cannot be readmitted) and `31` September 2026 discharges (right-censored `<30 days` before the `2026-10-01` snapshot).

---

### 4.2 Confounder Selection & Statistical Methodology

* **Selected Clinical Confounders:** Chosen *a priori* from Heart Failure pathophysiology and verified via Table 1 (`hf_statistical_report.txt`):
  * **Age (per +10 years)** & **Renal Function (CKD-EPI 2021 race-free eGFR, per +10 mL/min/1.73m²):** Both strongly confound NT-proBNP because renal clearance drops with age/CKD (mean age rises from `69.0y` in Q1 to `89.9y` in Q4; eGFR drops from `68.7` to `49.6`, both $p < 0.001$).
  * **Severity & Case Context:** **NYHA Class IV (`I50.14` vs. `I50.13`)** (`20.0%` in Q1 → `59.2%` in Q4, $p < 0.001$), **Primary vs. Secondary HF (`HD` vs. `ND`)**, **Sex**, **Emergency Admission**, and **Hospital Fixed Effects** (KNM reference, KAH, KKL, SKB).
* **Model Choices & Parsimony (Why Not Black-Box ML Here):**
  * **Outcome A (Log-LOS OLS, `n = 478`, Adj $R^2 = 0.460$):** Naturally handles right-skewed LOS and yields multiplicative `% change` effects ($100 \times (e^\beta - 1)$) with patient-clustered SEs.
  * **Outcome B (Multivariable Logistic Regression, `n = 432`, `42` events, `AUC = 0.756`):** Deliberately kept parsimonious at **5 clinically essential predictors** (`log2_adm_ntprobnp`, `age_10yr`, `egfr_10unit`, `is_nyha_iv`, `is_hd`) to respect the **Events-Per-Variable rule (`EPV = 42 / 5 = 8.4`)** and avoid overfitting or quasi-complete separation. Heavy tree ensembles (XGBoost/RF) were intentionally avoided on 42 events (`~8.4` events per CV fold) and scoped for future scaling (`>2,000` stays).

---

### 4.3 Summary of Results (With 95% Confidence Intervals)

#### Unadjusted Quartile Gradient & Multivariable Primary Models

| Metric / Predictor | Q1 (`172–1,546`) | Q2 (`1,546–2,967`) | Q3 (`2,967–5,573`) | Q4 (`5,573–35,000`) | Trend / Model $p$ |
| :--- | ---: | ---: | ---: | ---: | :---: |
| **LOS Median [IQR], days (`n = 479`)** | `8.2 [6.2–12.7]` | `10.1 [7.0–14.9]` | `11.2 [8.4–18.0]` | **`18.3 [12.1–25.2]`** | KW `< 0.001` ($\rho = 0.419$) |
| **30d Readmission Rate (`n = 433`)** | `2.7%` (`3/111`) | `2.9%` (`3/104`) | **`12.7%`** (`14/110`) | **`20.4%`** (`22/108`) | $\chi^2 = 26.91$, **`< 0.001`** |

* **Adjusted Outcome A (Log-LOS OLS, `n = 478`, Adj $R^2 = 0.460$):**
  * **Admission NT-proBNP (per 2× doubling):** **`+16.5%` [95% CI `+12.3%`, `+20.8%`]**, **$p < 0.001$**
  * **Age (per +10 yrs):** `+6.1%` [`+1.8%`, `+10.6%`], $p = 0.005$ | **Primary HF (HD vs. ND):** `-8.7%` [`-16.0%`, `-0.8%`], $p = 0.032$ | **Emergency admission:** `-47.7%` [`-52.5%`, `-42.3%`], $p < 0.001$ *(elective non-emergency admissions are enriched with long-stay geriatric/transfer cases)* | **Female sex, eGFR, NYHA IV, Hospital FEs:** all $p > 0.11$ (non-significant once NT-proBNP is controlled).
* **Adjusted Outcome B (Multivariable Logit, `n = 432`, `42` events, `AUC = 0.756`):**
  * **Admission NT-proBNP (per 2× doubling):** **`OR = 1.80` [95% CI `1.16`, `2.80`]**, **$p = 0.009$** — the **sole statistically significant predictor** (`Age OR 1.14`, `eGFR OR 0.94`, `NYHA IV OR 0.87`, `HD OR 0.59`, all $p > 0.10$).
* **Discrimination & Clinical Triage Cutoff (`hf_04_roc_curves`):**
  * Admission NT-proBNP alone achieves **`AUC = 0.747`**, capturing virtually all predictive signal of the 5-predictor model (`AUC = 0.756`), outperforming Last In-Hospital NT-proBNP (`0.740`) and In-Hospital `% Change` (`0.471`).
  * **Youden's $J$ optimal threshold:** **`>= 4,287 pg/mL`** yields **Sensitivity `79%`** and **Specificity `69%`** (reflecting the sharp empirical risk jump above `~3,000 pg/mL`).

#### 7-Model Sensitivity & Robustness Suite (Effect per 2× Doubling of NT-proBNP)

| Specification | LOS $n$ | Adjusted LOS `% [95% CI]` | LOS $p$ | Readm Events/$n$ | Adjusted Readm `OR [95% CI]` | Readm $p$ | AUC |
| :--- | ---: | :--- | :---: | :---: | :--- | :---: | :---: |
| **1. Primary cohort (`HD+ND`, `0–24h`)** | 478 | **`+16.5% [+12.3, +20.8]`** | `<0.001` | 42 / 432 | **`1.80 [1.16, 2.80]`** | `0.009` | `0.756` |
| **2. Primary HF only (`HD` only)** | 278 | `+19.0% [+13.0, +25.4]` | `<0.001` | 20 / 258 | `2.07 [1.01, 4.24]` | `0.046` | `0.787` |
| **3. Exclude in-hospital deaths (LOS)** | 463 | `+16.5% [+12.4, +20.8]` | `<0.001` | 42 / 432 | `1.80 [1.16, 2.80]` | `0.009` | `0.756` |
| **4. Exclude implausible age (`>110y`)** | 474 | `+16.5% [+12.4, +20.9]` | `<0.001` | 42 / 430 | `1.76 [1.13, 2.73]` | `0.012` | `0.758` |
| **5. Exclude `>35,000` assay ceiling** | 474 | `+16.3% [+12.0, +20.8]` | `<0.001` | 40 / 428 | `1.79 [1.13, 2.83]` | `0.013` | `0.748` |
| **6. Index (1st) HF stay per patient** | 426 | `+16.7% [+12.1, +21.4]` | `<0.001` | 42 / 388 | `1.71 [1.11, 2.64]` | `0.016` | `0.767` |
| **7. Unharmonized (drop Hafen lab)** | 376 | `+18.8% [+14.2, +23.5]` | `<0.001` | 36 / 342 | `1.74 [1.07, 2.85]` | `0.027` | `0.755` |

---

### 4.4 Data Limitations & Synthetic-Data Forensics

1. **Synthetic Serial Trajectory Artifact (`hf_02` right panel):** Among `428` stays with repeat in-hospital NT-proBNP draws, in-hospital `% change` collapsed onto two exact horizontal stripes—**`−35.0%`** (`1` follow-up draw: `× 0.65`) and **`−57.8%`** (`2` follow-up draws: `× 0.65² = 0.4225`)—yielding zero prognostic separation ($p = 0.543$, `AUC = 0.471`). Real clinical cohorts show prognostic value in discharge decongestion (`>= 30%` drop), so this synthetic constant-multiplier artifact must be flagged before drawing clinical conclusions about repeat testing.
2. **Unmeasured Clinical Confounders:** Structured EHR tables lack **left ventricular ejection fraction (LVEF: HFrEF vs. HFpEF)**, BMI/obesity (which suppresses NT-proBNP), outpatient GDMT adherence, frailty, and social discharge barriers. (Notably, structured `CAD` and `COPD` codes were also `0.0%` in this synthetic HF cohort.)
3. **Outcome Ascertainment & Competing Risks:** Readmissions to hospitals *outside* Klinikgruppe Nordstadt and out-of-hospital post-discharge deaths are unobserved; the `15` in-hospital deaths were excluded rather than modeled via Fine–Gray competing-risk survival analysis.
4. **Statistical Power & Sample Size:** With `42` readmission events (`EPV = 8.4`), confidence intervals on readmission ORs are moderate and out-of-sample ML calibration requires larger multi-year cohorts.

---

## Part 5: Pseudonymized Native FHIR R4 Export & Validation Audit

Implemented in `src/05_fhir_export.py`, exporting the exact **479-stay Heart Failure cohort (`427` unique patients)** from Silver/Gold plus medication administrations.

### 5.1 Export Format & Resource Manifest (`60,524` Resources, `44.65 MB` Uncompressed)

* **Primary Format — FHIR Bulk Data NDJSON (`outputs/fhir/*.ndjson`):** One line-delimited JSON file per resource type, matching the HL7 FHIR Bulk Data (`$export`) research standard for streaming FDZ ingestion.
* **Companion Sample — 1-Patient Collection Bundle (`outputs/fhir/sample_patient_bundle.json`):** `63` linked resources covering **all 8 resource types** (including composite Blood Pressure panels, censored/standard labs, ICD-10-GM diagnoses, OPS procedures, Coverage, Organizations, and ATC/PZN MedicationAdministrations) for instant human review and HL7 CLI cross-reference validation.

| Resource Type | Brief Status | Count | Size (KB) | German Standards & Modeling Highlights |
| :--- | :---: | ---: | ---: | :--- |
| **`Patient`** | Mandatory | 427 | 233.9 | MII-KDS pseudonymized orientation (`PSEUDED` tag, HMAC `psn-*` ID, coarsened `birthDate` & 3-digit PLZ) |
| **`Encounter`** | Mandatory | 479 | 304.4 | Physical inpatient stays (`class = IMP`), shifted UTC `period`, `serviceProvider`, §301 `Fachabteilungsschluessel` |
| **`Condition`** | Mandatory | 1,669 | 1,726.6 | Deduplicated confirmed **ICD-10-GM** (`http://fhir.de/CodeSystem/bfarm/icd-10-gm`) + German Basisprofile `diagnosesicherheit` & `seitenlokalisation` extensions; free text dropped |
| **`Observation`** | Mandatory | 37,616 | 28,438.1 | `13,975` harmonized labs (**LOINC + UCUM**, native `comparator = ">"` for `>35,000`) + `23,641` vitals (composite BP `85354-9` with Sys/Dia `component[]`, SpO2 dual magic LOINC `2708-6` + `59408-5`, non-LOINC scores on local CodeSystem, `performer` = hospital `Organization`) |
| **`Procedure`** | Mandatory | 479 | 222.9 | **BfArM OPS** (`http://fhir.de/CodeSystem/bfarm/ops`) + reconciled `bodySite` laterality |
| **`Organization`** | Optional | 16 | 7.1 | `4` Nordstadt hospitals + `12` insurers with German **ARGE IK** (`http://fhir.de/sid/arge-ik/iknr`) |
| **`Coverage`** | Optional | 418 | 139.8 | German Basisprofile `versicherungsart-de-basis` (`GKV`/`PKV`/`BG`/`SEL`) + `payor` → `Organization`; `member_number` dropped |
| **`MedicationAdministration`** | Optional | 19,420 | 14,644.5 | Dual German **BfArM ATC** (`http://fhir.de/CodeSystem/bfarm/atc`) + **IFA PZN** (`http://fhir.de/CodeSystem/ifa/pzn`), SNOMED CT routes, UCUM doses, Encounter linked via `context` |

---

### 5.2 DSGVO / MII Pseudonymization & *Treuhandstelle* Governance Matrix

Although the source dataset is *synthetic*, structurally it represents raw directly identifying EHR data (`IDAT`). Before release to an external **Forschungsdatenzentrum (FDZ)**, `IDAT` and `MDAT` are strictly separated under **DSGVO Art. 5(1)(c)** (data minimization) and the German **MII / TMF Treuhandstelle** model:

| Attribute / Data Class | Action | Output Representation | Governance Rationale (Privacy vs. Research Utility) |
| :--- | :---: | :--- | :--- |
| `given_name`, `family_name`, `birth_name`, `academic_title` | **DROP** | Omitted completely | Direct personal identifiers (`IDAT`); zero scientific utility. |
| `kvnr`, `mrn`, `pkv_number`, `coverage.member_number` | **DROP** | Omitted completely | **Critical German FDZ rule:** Raw 10-digit KVNR is a lifelong direct personal identifier enabling cross-institution linkage and must **never** be transmitted to an external FDZ (only institutional `IK` numbers are exported). |
| `condition_detail.free_text` | **DROP** | Omitted completely | Free-text clinical notes carry high risk of embedded patient/clinician names and exact dates. |
| `master_person_id`, `stay_id`, record UUIDs | **PSEUDONYMIZE** | Deterministic **HMAC-SHA256** (`psn-*`, `enc-*`, etc.) with env-injected secret salt | Irreversible without the secret salt, yet preserves 100% longitudinal multi-stay linkage within the project. |
| `birth_date` | **COARSEN / OMIT** | `YYYY-MM` (`<90y`); `YYYY` (`>=90y`); omitted if `dq_implausible_age` (`>110y`) | Prevents exact DOB + sex + PLZ singling-out while retaining accurate age adjustment. |
| `address` (`street`, `city`, `postal_code`) | **COARSEN** | 3-digit PLZ prefix + `country = "DE"` only | Eliminates street/city re-identification while preserving regional epidemiology. |
| All clinical & encounter timestamps | **DATE-SHIFT** | Consistent patient-specific HMAC offset in **`[-30, +30]` days** (non-zero) | Masks exact calendar visit dates against external linkage attacks while preserving **100% exact LOS, 0.3–1.2h admission lab windows, and 30-day readmission intervals**. |
| Re-identification mapping (`master_person_id ↔ psn-*` + `date_shift_days`) | **ISOLATE** | `outputs/private/private_treuhandstelle_key.csv` (`427` rows) | Strictly excluded via `.gitignore`, blocked by a hard exception inside `db_utils.mirror_to_onedrive()`, and omitted from FDZ export archives — simulating a separated German *Treuhandstelle*. |

---

### 5.3 Validation Audit Results (Python 100% Scan + Official HL7 FHIR Validator)

Full verbatim validator logs are stored in `outputs/fhir/fhir_validation_report.txt`.

1. **100% Cohort Python Structural, Reference & Zero-PII-Leak Audit (`60,524` resources):**
   * Missing required FHIR R4 fields: **`0`**
   * Broken cross-resource references (`subject`, `beneficiary`, `encounter`, `context`, `serviceProvider`, `payor`): **`0`**
   * PII token leakage hits across all 8 `.ndjson` files + `sample_patient_bundle.json` (checked against all patient names, KVNRs, MRNs, and PKV numbers): **`0`**
2. **Official HL7 FHIR Validator CLI (`v7.0.10`, OpenJDK 21):**
   * **Iterative Validation Catch & Fix:** An initial base-R4 run (`-version 4.0.1 -tx n/a`) flagged `7` errors (`5` unrecognized German `icd-10-gm-diagnosesicherheit` extensions because the German Basisprofile package was not loaded, plus `2` missing FHIR R4 magic LOINC `2708-6` codes required alongside pulse-oximetry `59408-5` under the `oxygensat|4.0.1` profile) and `200` warnings. Loading **`-ig de.basisprofil.r4#1.5.4 -jurisdiction urn:iso:std:iso:3166#DE`**, adding magic LOINC `2708-6` for SpO2, and attaching `Observation.performer` resolved all `7` errors and eliminated `23` warnings.
   * **Final Official Result (`Exit code: 0`):**
     ```text
     Command: java -jar C:\tools\fhir\validator_cli.jar C:\code\case\outputs\fhir\sample_patient_bundle.json
              -version 4.0.1 -ig de.basisprofil.r4#1.5.4 -jurisdiction urn:iso:std:iso:3166#DE -tx n/a
     Result : Success: 0 errors, 177 warnings, 44 notes
     ```
   * **Nature of Remaining `177` Warnings (All Non-Fatal & Expected):** Offline `-tx n/a` mode skips remote terminology-server verification of UCUM units and external German code systems (`bfarm/icd-10-gm`, `bfarm/ops`, `bfarm/atc`, `ifa/pzn`, KBV ValueSets), and HTML narratives (`dom-6`) are intentionally omitted to keep Bulk Data NDJSON payloads lean for FDZ ingestion. In production, connecting to a German **Ontoserver** terminology service and validating directly against full **MII KDS** profiles (`MII_PR_Person_PatientPseudonymisiert`, `MII_PR_Labor_Laboruntersuchung`) closes these offline warnings.
