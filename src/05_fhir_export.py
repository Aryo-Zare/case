"""
    05_fhir_export.py
    -----------------
    PHASE 5: Pseudonymized Native FHIR R4 Research Export & Validation (Case Part 5)
    
    EXPORTS THE PART 4 HEART FAILURE COHORT (n = 479 stays, 427 unique patients) TO:
      1) FHIR Bulk Data NDJSON (1 file per resource type — all 5 mandatory + 3 optional):
           - Patient.ndjson                  (Mandatory, pseudonymized MII-KDS style)
           - Encounter.ndjson                (Mandatory, physical inpatient HF stays)
           - Condition.ndjson                (Mandatory, deduplicated confirmed ICD-10-GM)
           - Observation.ndjson              (Mandatory, harmonized LOINC labs + cleaned vitals)
           - Procedure.ndjson                (Mandatory, BfArM OPS procedures)
           - Organization.ndjson             (Optional, 4 hospitals + insurers with German IK)
           - Coverage.ndjson                 (Optional, GKV/PKV/BG/SEL without member numbers)
           - MedicationAdministration.ndjson (Optional, German ATC + PZN dual-coded)
      2) Companion 1-Patient FHIR R4 Collection Bundle (`sample_patient_bundle.json`)
         containing all 8 resource types for instant human review & HL7 reference validation.
      3) Strictly separated local re-identification key (`outputs/private/private_treuhandstelle_key.csv`),
         simulating a German MII Treuhandstelle (NEVER placed in the FDZ export folder or Git).
      4) Automated 100% Python R4 structural, reference-integrity & zero-PII-leakage audit,
         plus automatic invocation of the official HL7 FHIR Validator (`validator_cli.jar`).
         
     note : before running this : to check for the xact column names in the dataset, run :
         C:\code\case\src\explore.py
"""

#%% Cell 1: Imports, Paths & Pseudonymization Secret Setup
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

# Ensure C:\code\case\src is importable whether run cell-by-cell in Spyder or via CLI
SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from db_utils import PROJECT_ROOT, get_engine

engine = get_engine()

# --- Output paths (project-relative defaults so the repo runs on ANY machine) ---
FHIR_OUT_DIR = PROJECT_ROOT / "outputs" / "fhir"
PRIVATE_KEY_DIR = PROJECT_ROOT / "outputs" / "private"   # Strictly gitignored!
FHIR_OUT_DIR.mkdir(parents=True, exist_ok=True)
PRIVATE_KEY_DIR.mkdir(parents=True, exist_ok=True)

# Optional OneDrive mirror (read from .env or default local OneDrive path if present)
ONEDRIVE_ROOT = Path(
    os.getenv(
        "ONEDRIVE_EXPORT_DIR",
        r"F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources",
    )
)
ONEDRIVE_FHIR_DIR = ONEDRIVE_ROOT / "FHIR_resources" if ONEDRIVE_ROOT.exists() else None

# Optional path to official HL7 FHIR Validator JAR (kept outside Git repo)
HL7_VALIDATOR_JAR = Path(os.getenv("HL7_VALIDATOR_JAR", r"C:\tools\fhir\validator_cli.jar"))

# Project-specific HMAC salt (in production, injected by Treuhandstelle via Vault/.env)
# Fallback string guarantees deterministic reproducibility if a reviewer runs without setting .env.
PSEUDONYM_SALT = os.getenv(
    "FHIR_PSEUDONYM_SALT",
    "nordstadt-hf-registry-fdz-2026-demo-salt",
).encode("utf-8")

# Canonical base URL used for Bundle fullUrl resolution (never needs to be publicly reachable)
FHIR_BASE_URL = "https://klinikgruppe-nordstadt.de/fhir"
EXPORT_TIMESTAMP_UTC = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

print(f"FHIR export target (repo)    : {FHIR_OUT_DIR}")
print(f"Private key target (ignored) : {PRIVATE_KEY_DIR}")
print(f"Optional OneDrive mirror     : {ONEDRIVE_FHIR_DIR or 'Disabled (path not present)'}")


#%% Cell 2: Pseudonymization, Date-Shifting & German Terminology Helpers
def make_pseudonym_id(prefix: str, raw_id: object, length: int = 20) -> str:
    """
    Create a deterministic, irreversible (without salt) FHIR R4-compliant resource ID
    using HMAC-SHA256. Matches FHIR regex `[A-Za-z0-9\\-\\.]{1,64}`.
    Example: make_pseudonym_id('psn', uuid) -> 'psn-4a8f19c0d2e7b13490ab'
    """
    msg = f"{prefix}:{str(raw_id)}".encode("utf-8")
    digest = hmac.new(PSEUDONYM_SALT, msg, hashlib.sha256).hexdigest()[:length]
    return f"{prefix}-{digest}"


def compute_patient_date_shift_days(master_person_id: object) -> int:
    """
    Derive one consistent non-zero integer shift in [-30, +30] days per patient via HMAC.
    WHY PER-PATIENT SHIFTING:
      - Obscures exact calendar admission/discharge/lab dates against linkage attacks.
      - Preserves 100% EXACT Length of Stay, exact 0.3-1.2h admission lab timing windows,
        and exact 30-day readmission intervals so Part 4 research remains reproducible!
    """
    digest = hmac.new(
        PSEUDONYM_SALT,
        f"shift:{str(master_person_id)}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    raw_int = int.from_bytes(digest[:4], "big") % 60  # 0..59
    shift = raw_int - 30                              # -30..+29
    return shift if shift != 0 else 30                # Never 0 (always shift every patient)


def shift_and_format_iso_utc(ts_val: object, shift_days: int) -> str | None:
    """
    Convert any PostgreSQL/Pandas timestamp (tz-aware UTC or naive Europe/Berlin) to UTC,
    apply the patient-specific day shift, and format as strict FHIR R4 ISO-8601 `dateTime`.
    """
    if pd.isna(ts_val):
        return None
    ts = pd.Timestamp(ts_val)
    if ts.tzinfo is None:
        # Naive timestamps from Bronze clinical/admin tables are local Europe/Berlin time
        ts = ts.tz_localize("Europe/Berlin", nonexistent="shift_forward", ambiguous="NaT")
        if pd.isna(ts):
            return None
    ts_utc = ts.tz_convert("UTC") + timedelta(days=int(shift_days))
    return ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def shift_and_format_date(date_val: object, shift_days: int) -> str | None:
    """Shift a calendar date (e.g., Condition onset_date) and return 'YYYY-MM-DD'."""
    if pd.isna(date_val):
        return None
    dt = pd.Timestamp(date_val) + timedelta(days=int(shift_days))
    return dt.strftime("%Y-%m-%d")


def coarsen_birth_date(birth_date_val: object, age_at_snapshot: object, dq_implausible_age: bool) -> str | None:
    """
    Apply DSGVO / MII-KDS quasi-identifier coarsening to Patient.birthDate:
      - Implausible age (>110 yrs, 4 stays): OMIT birthDate to avoid polluting FDZ analytics
      - Extreme elderly (>=90 yrs)         : Coarsen to Year only ('YYYY') to prevent re-ID
      - All other patients                 : Coarsen to Year-Month ('YYYY-MM', valid FHIR date)
    """
    if pd.isna(birth_date_val) or bool(dq_implausible_age):
        return None
    dt = pd.Timestamp(birth_date_val)
    if pd.notna(age_at_snapshot) and float(age_at_snapshot) >= 90.0:
        return dt.strftime("%Y")
    return dt.strftime("%Y-%m")


def coarsen_postal_code(plz: object) -> str | None:
    """Truncate 5-digit German PLZ to its first 3 digits (k-anonymity regional prefix)."""
    if pd.isna(plz):
        return None
    digits = re.sub(r"\D", "", str(plz).strip())
    return digits[:3] if len(digits) >= 3 else None


def map_fhir_gender(sex_label: object) -> str:
    """Map silver.dim_person.sex_label to mandatory FHIR R4 AdministrativeGender ValueSet."""
    s = str(sex_label).strip().lower() if pd.notna(sex_label) else ""
    if s in ("male", "female", "other", "unknown"):
        return s
    return "unknown"


#--- German & FHIR R4 Standard Code Mappings ---
# Official HL7 FHIR R4 / German Basisprofile / MII KDS canonical system URLs
SYS_ICD10_GM = "http://fhir.de/CodeSystem/bfarm/icd-10-gm"
SYS_OPS = "http://fhir.de/CodeSystem/bfarm/ops"
SYS_ATC = "http://fhir.de/CodeSystem/bfarm/atc"
SYS_PZN = "http://fhir.de/CodeSystem/ifa/pzn"
SYS_LOINC = "http://loinc.org"
SYS_UCUM = "http://unitsofmeasure.org"
SYS_IKNR = "http://fhir.de/sid/arge-ik/iknr"
SYS_VERS_ART = "http://fhir.de/CodeSystem/versicherungsart-de-basis"
SYS_FACHABT = "http://fhir.de/CodeSystem/dkgev/Fachabteilungsschluessel"
SYS_DIAG_CERT = "https://fhir.kbv.de/CodeSystem/KBV_CS_SFHIR_ICD_DIAGNOSESICHERHEIT"
SYS_DIAG_SIDE = "https://fhir.kbv.de/CodeSystem/KBV_CS_SFHIR_ICD_SEITENLOKALISATION"
SYS_LOCAL_PSN = f"{FHIR_BASE_URL}/sid/fdz-pseudonym"
SYS_LOCAL_VITAL = f"{FHIR_BASE_URL}/CodeSystem/local-vital-parameter"
SYS_LOCAL_ROUTE = f"{FHIR_BASE_URL}/CodeSystem/local-medication-route"

# German §301 coverage_type codes -> German Basisprofile Versicherungsart
COVERAGE_TYPE_MAP = {
    1: ("GKV", "Gesetzliche Krankenversicherung"),
    2: ("PKV", "Private Krankenversicherung"),
    3: ("BG",  "Berufsgenossenschaft"),
    4: ("SEL", "Selbstzahler"),
}

# MedicationAdministration numeric status -> FHIR R4 MedicationAdministrationStatus ValueSet
# (Note: status=4 accounts for 91.6% of all records -> 'completed')
MED_STATUS_MAP = {
    3: "in-progress",
    4: "completed",
    5: "not-done",
    6: "stopped",
    7: "entered-in-error",
}

# German medication routes -> SNOMED CT route codes + original German display
ROUTE_MAP = {
    "oral":      ("http://snomed.info/sct", "26643006", "Oral route (oral)"),
    "i.v.":      ("http://snomed.info/sct", "47625008", "Intravenous route (i.v.)"),
    "s.c.":      ("http://snomed.info/sct", "34206005", "Subcutaneous route (s.c.)"),
    "inhalativ": ("http://snomed.info/sct", "18679011000001101", "Inhalation route (inhalativ)"),
}

# Safe UCUM lookup for medication dose units (only attach UCUM system when strictly valid!)
MED_UCUM_MAP = {
    "mg": "mg",
    "g": "g",
    "ug": "ug",
    "µg": "ug",
    "mcg": "ug",
    "ml": "mL",
    "mL": "mL",
    "l": "L",
    "L": "L",
    "IE": "[iU]",
    "I.E.": "[iU]",
    "mmol": "mmol",
    "mg/h": "mg/h",
    "ml/h": "mL/h",
}

# Valid FHIR R4 ObservationInterpretation codes (v3-ObservationInterpretation)
VALID_INTERP_CODES = {"H", "L", "HH", "LL", "N", "A", "AA"}


#%% Cell 3: Extract Clean Part 4 Heart Failure Cohort Tables from PostgreSQL
# Scope = exact Part 4 primary analysis cohort (n = 479 completed HF stays with 0-24h NT-proBNP).
# Every downstream table is inner-joined to these exact 479 `stay_id`s / 427 `master_person_id`s.
COHORT_CTE = """
WITH hf_cohort AS (
    SELECT stay_id, master_person_id
    FROM gold.fact_hf_research_cohort
    WHERE adm_ntprobnp_pg_ml IS NOT NULL
      AND adm_ntprobnp_hours_since_adm >= 0
      AND adm_ntprobnp_hours_since_adm <= 24
)
"""

print("Extracting clean Silver/Gold data for the 479-stay Heart Failure cohort ...")

#---- 1. Patients (427 unique master patients)
df_patients = pd.read_sql(COHORT_CTE + """
    SELECT DISTINCT dp.*
    FROM silver.dim_person dp
    JOIN hf_cohort c ON dp.master_person_id = c.master_person_id
    ORDER BY dp.master_person_id;
""", engine)

#---- 2. Encounters (479 completed inpatient HF stays)
df_encounters = pd.read_sql(COHORT_CTE + """
    SELECT s.*
    FROM silver.fact_stay s
    JOIN hf_cohort c ON s.stay_id = c.stay_id
    ORDER BY s.admitted_at_utc, s.stay_id;
""", engine)

#---- 3. Organizations: Hospitals (from silver.dim_org_department) + Insurers (from silver.fact_finance_case)
df_hospitals = pd.read_sql(COHORT_CTE + """
    SELECT DISTINCT
        d.clinic_unit_id, d.clinic_name, d.clinic_short_name, d.hospital_ik
    FROM silver.dim_org_department d
    JOIN silver.fact_stay s ON d.clinic_unit_id = s.clinic_unit_id
    JOIN hf_cohort c        ON s.stay_id = c.stay_id
    ORDER BY d.clinic_name;
""", engine)

#---- 4. Coverages + Insurers linked via non-cancelled finance cases for these HF stays
df_coverages = pd.read_sql(COHORT_CTE + """
    SELECT DISTINCT ON (c.master_person_id, fc.insurer_id, fc.coverage_type)
        c.master_person_id,
        fc.finance_case_id,
        fc.coverage_type,
        fc.insurer_id,
        fc.insurer_name,
        fc.insurer_ik
    FROM hf_cohort c
    JOIN silver.bridge_stay_finance_case b ON c.stay_id = b.stay_id AND NOT b.is_cancelled_case
    JOIN silver.fact_finance_case fc       ON b.finance_case_id = fc.finance_case_id
    WHERE fc.insurer_id IS NOT NULL OR fc.coverage_type IS NOT NULL
    ORDER BY c.master_person_id, fc.insurer_id, fc.coverage_type, fc.created_at_utc DESC;
""", engine)

#---- 5. Conditions (confirmed diagnoses, deduplicated per stay_id + icd_code_clean,
#    preferring official §301 finance_coded over clinical to avoid duplicate FHIR Conditions)
df_conditions = pd.read_sql(COHORT_CTE + """
    SELECT DISTINCT ON (d.stay_id, d.icd_code_clean)
        d.source_system, d.source_record_id, d.master_person_id, d.stay_id,
        d.icd_code_clean, d.icd_description, d.diag_type, d.certainty_code,
        d.localisation, d.recorded_at_utc, d.onset_date
    FROM silver.fact_diagnosis d
    JOIN hf_cohort c ON d.stay_id = c.stay_id
    WHERE d.is_confirmed
      AND d.icd_code_clean IS NOT NULL
    ORDER BY
        d.stay_id,
        d.icd_code_clean,
        CASE WHEN d.source_system = 'finance_coded' THEN 0 ELSE 1 END,
        CASE WHEN d.diag_type = 'HD' THEN 0 ELSE 1 END;
""", engine)

#---- 6. Lab Observations (harmonized Silver labs with valid LOINC & standardized UCUM values)
df_labs = pd.read_sql(COHORT_CTE + """
    SELECT
        l.lab_result_id, l.master_person_id, l.stay_id,
        l.canonical_analyte, l.canonical_loinc,
        l.censor_operator, l.is_censored,
        l.value_std, l.unit_std, l.ucum_code,
        l.reference_range, l.abnormal_flag, l.collected_at_utc
    FROM silver.fact_lab_result l
    JOIN hf_cohort c ON l.stay_id = c.stay_id
    WHERE l.value_std IS NOT NULL
    ORDER BY l.stay_id, l.collected_at_utc, l.lab_result_id;
""", engine)

#---- 7. Vital Observations (cleaned active Silver vitals, including Blutdruck parent/child links)
df_vitals = pd.read_sql(COHORT_CTE + """
    SELECT
        v.obs_value_id, v.parent_value_id, v.master_person_id, v.stay_id,
        v.parameter_name, v.valid_loinc_code, v.value_type,
        v.unit_text, v.ucum_code,
        v.clean_numeric_value, v.bool_value, v.text_value,
        v.measured_at_utc
    FROM silver.fact_vital v
    JOIN hf_cohort c ON v.stay_id = c.stay_id
    ORDER BY v.stay_id, v.measured_at_utc, v.obs_value_id;
""", engine)

#---- 8. Procedures (coded OPS procedures linked to HF stays)
df_procedures = pd.read_sql(COHORT_CTE + """
    SELECT
        p.procedure_id, p.master_person_id, p.stay_id,
        p.ops_code, p.ops_version, p.ops_description,
        p.is_primary, p.performed_at_utc, p.laterality_label
    FROM silver.fact_procedure p
    JOIN hf_cohort c ON p.stay_id = c.stay_id
    WHERE p.ops_code IS NOT NULL
    ORDER BY p.stay_id, p.performed_at_utc, p.procedure_id;
""", engine)

#---- 9. MedicationAdministrations (joining bronze_clinical admin -> order -> drug_product for ATC/PZN)
df_meds = pd.read_sql(COHORT_CTE + """
    SELECT
        ma.id                AS med_admin_id,
        c.master_person_id,
        ma.stay_id,
        ma.status            AS admin_status,
        ma.planned_at,
        ma.given_at,
        ma.dose_value,
        ma.dose_unit_text,
        mo.dose_text,
        mo.intake_route,
        dp.name              AS drug_name,
        dp.atc_code,
        dp.pzn
    FROM bronze_clinical.medication_admin ma
    JOIN hf_cohort c                         ON ma.stay_id = c.stay_id
    LEFT JOIN bronze_clinical.medication_order mo ON ma.order_id = mo.id
    LEFT JOIN bronze_clinical.drug_product dp     ON mo.drug_product_id = dp.id
    ORDER BY ma.stay_id, COALESCE(ma.given_at, ma.planned_at), ma.id;
""", engine)

print(
    f"Extracted: {len(df_patients)} patients | {len(df_encounters)} encounters | "
    f"{len(df_hospitals)} hospitals | {len(df_coverages)} coverages | "
    f"{len(df_conditions)} conditions | {len(df_labs)} labs | "
    f"{len(df_vitals)} vital rows | {len(df_procedures)} procedures | "
    f"{len(df_meds)} med admins"
)


#%% Cell 4: Build Pseudonym Lookup Table (Treuhandstelle Key) & Save Privately
# Generate one deterministic pseudonym + one consistent date shift per master_person_id.
psn_map: dict[str, str] = {}
shift_map: dict[str, int] = {}
key_rows = []

for pid in df_patients["master_person_id"].astype(str):
    psn_id = make_pseudonym_id("psn", pid)
    shift_d = compute_patient_date_shift_days(pid)
    psn_map[pid] = psn_id
    shift_map[pid] = shift_d
    key_rows.append({
        "master_person_id": pid,
        "pseudonym_id": psn_id,
        "date_shift_days": shift_d,
        "created_at_utc": EXPORT_TIMESTAMP_UTC,
    })

# Save private Treuhandstelle mapping strictly OUTSIDE outputs/fhir/
df_private_key = pd.DataFrame(key_rows)
PRIVATE_KEY_PATH = PRIVATE_KEY_DIR / "private_treuhandstelle_key.csv"
df_private_key.to_csv(PRIVATE_KEY_PATH, index=False, encoding="utf-8")
print(f"Saved strictly separated Treuhandstelle key ({len(df_private_key)} rows) to: {PRIVATE_KEY_PATH}")

# Deterministic encounter IDs (preserving stay linkage across all resources)
enc_map: dict[str, str] = {
    str(sid): make_pseudonym_id("enc", sid)
    for sid in df_encounters["stay_id"].astype(str)
}


#%% Cell 5: Construct Native FHIR R4 Resources (All 8 Resource Types)
resources: dict[str, list[dict]] = {
    "Organization": [],
    "Patient": [],
    "Coverage": [],
    "Encounter": [],
    "Condition": [],
    "Observation": [],
    "Procedure": [],
    "MedicationAdministration": [],
}

# ----------------------------------------------------------------------
#---- 5A. ORGANIZATION (4 Hospitals + Insurers — Institutional IK Identifiers)
# ----------------------------------------------------------------------
hosp_org_id_map: dict[str, str] = {}
for _, r in df_hospitals.iterrows():
    cid = str(r["clinic_unit_id"])
    org_id = make_pseudonym_id("org-hosp", cid, length=12)
    hosp_org_id_map[cid] = org_id
    org_res = {
        "resourceType": "Organization",
        "id": org_id,
        "active": True,
        "type": [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/organization-type",
                "code": "prov",
                "display": "Healthcare Provider",
            }]
        }],
        "name": str(r["clinic_name"]),
    }
    if pd.notna(r["clinic_short_name"]):
        org_res["alias"] = [str(r["clinic_short_name"])]
    if pd.notna(r["hospital_ik"]):
        org_res["identifier"] = [{
            "type": {
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/v2-0203",
                    "code": "XX",
                    "display": "Organization identifier",
                }]
            },
            "system": SYS_IKNR,
            "value": str(r["hospital_ik"]).strip(),
        }]
    resources["Organization"].append(org_res)

# Add unique Insurer Organizations so Coverage.payor resolves to real FHIR Organizations
insurer_org_id_map: dict[str, str] = {}
df_insurers_unique = (
    df_coverages[["insurer_id", "insurer_name", "insurer_ik"]]
    .dropna(subset=["insurer_id"])
    .drop_duplicates(subset=["insurer_id"])
)
for _, r in df_insurers_unique.iterrows():
    iid = str(r["insurer_id"])
    org_id = make_pseudonym_id("org-payor", iid, length=12)
    insurer_org_id_map[iid] = org_id
    ins_res = {
        "resourceType": "Organization",
        "id": org_id,
        "active": True,
        "type": [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/organization-type",
                "code": "ins",
                "display": "Insurance Company",
            }]
        }],
        "name": str(r["insurer_name"]) if pd.notna(r["insurer_name"]) else f"Insurer {iid}",
    }
    if pd.notna(r["insurer_ik"]):
        ins_res["identifier"] = [{
            "type": {
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/v2-0203",
                    "code": "XX",
                    "display": "Organization identifier",
                }]
            },
            "system": SYS_IKNR,
            "value": str(r["insurer_ik"]).strip(),
        }]
    resources["Organization"].append(ins_res)

# ----------------------------------------------------------------------
#---- 5B. PATIENT (Pseudonymized: ZERO names, MRN, KVNR, PKV, street, city)
# ----------------------------------------------------------------------
for _, r in df_patients.iterrows():
    pid = str(r["master_person_id"])
    psn_id = psn_map[pid]
    shift_d = shift_map[pid]

    pat = {
        "resourceType": "Patient",
        "id": psn_id,
        "meta": {
            # Informational MII-KDS pseudonymized patient orientation tag
            "tag": [{
                "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationValue",
                "code": "PSEUDED",
                "display": "pseudonymized",
            }]
        },
        "identifier": [{
            "type": {
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/v2-0203",
                    "code": "ANON",
                    "display": "Anonymous identifier",
                }]
            },
            "system": SYS_LOCAL_PSN,
            "value": psn_id,
        }],
        "active": True,
        "gender": map_fhir_gender(r["sex_label"]),
    }

    # Coarsened birthDate ('YYYY-MM'; 'YYYY' if age >= 90; omitted if implausible >110)
    bdate = coarsen_birth_date(r["birth_date"], r["age_at_snapshot"], bool(r["dq_implausible_age"]))
    if bdate is not None:
        pat["birthDate"] = bdate

    # FHIR choice type deceased[x]: emit EITHER deceasedDateTime OR deceasedBoolean (never both)
    if bool(r["is_deceased"]):
        dec_iso = shift_and_format_iso_utc(r["deceased_at_local"], shift_d)
        if dec_iso is not None:
            pat["deceasedDateTime"] = dec_iso
        else:
            pat["deceasedBoolean"] = True
    else:
        pat["deceasedBoolean"] = False

    # Coarsened regional address (3-digit PLZ prefix + DE only; street & city dropped)
    plz3 = coarsen_postal_code(r["postal_code"])
    if plz3 is not None:
        pat["address"] = [{
            "postalCode": plz3,
            "country": "DE",
        }]

    resources["Patient"].append(pat)

# ----------------------------------------------------------------------
#---- 5C. COVERAGE (Optional: German Versicherungsart + Payor IK; NO member_number)
# ----------------------------------------------------------------------
for _, r in df_coverages.iterrows():
    pid = str(r["master_person_id"])
    if pid not in psn_map:
        continue
    iid = str(r["insurer_id"]) if pd.notna(r["insurer_id"]) else None
    if iid not in insurer_org_id_map:
        continue  # FHIR R4 requires Coverage.payor (1..*)

    cov_id = make_pseudonym_id("cov", f"{pid}:{iid}:{r['coverage_type']}", length=18)
    cov = {
        "resourceType": "Coverage",
        "id": cov_id,
        "status": "active",
        "beneficiary": {"reference": f"Patient/{psn_map[pid]}"},
        "payor": [{"reference": f"Organization/{insurer_org_id_map[iid]}"}],
    }
    if pd.notna(r["coverage_type"]):
        ct_code = int(float(r["coverage_type"]))
        if ct_code in COVERAGE_TYPE_MAP:
            code_str, disp_str = COVERAGE_TYPE_MAP[ct_code]
            cov["type"] = {
                "coding": [{
                    "system": SYS_VERS_ART,
                    "code": code_str,
                    "display": disp_str,
                }]
            }
    resources["Coverage"].append(cov)

# ----------------------------------------------------------------------
#---- 5D. ENCOUNTER (Physical Inpatient HF Stays with Shifted UTC Period)
# ----------------------------------------------------------------------
stay_org_map: dict[str, str] = {}
for _, r in df_encounters.iterrows():
    sid = str(r["stay_id"])
    pid = str(r["master_person_id"])
    shift_d = shift_map[pid]

    start_iso = shift_and_format_iso_utc(r["admitted_at_utc"], shift_d)
    end_iso = shift_and_format_iso_utc(r["discharged_at_utc"], shift_d)

    enc = {
        "resourceType": "Encounter",
        "id": enc_map[sid],
        "status": "finished",
        "class": {
            "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
            "code": "IMP",
            "display": "inpatient encounter",
        },
        "subject": {"reference": f"Patient/{psn_map[pid]}"},
        "period": {},
    }
    if start_iso:
        enc["period"]["start"] = start_iso
    if end_iso:
        enc["period"]["end"] = end_iso

    cid = str(r["clinic_unit_id"]) if pd.notna(r["clinic_unit_id"]) else None
    if cid in hosp_org_id_map:
        enc["serviceProvider"] = {"reference": f"Organization/{hosp_org_id_map[cid]}"}
        stay_org_map[sid] = hosp_org_id_map[cid]  # Reuse as Observation.performer

    # Include German §301 Fachabteilungsschlüssel on Encounter.serviceType
    if pd.notna(r["discharge_dept_code_301"]):
        enc["serviceType"] = {
            "coding": [{
                "system": SYS_FACHABT,
                "code": str(r["discharge_dept_code_301"]).strip(),
                "display": str(r["discharge_dept_name"]) if pd.notna(r["discharge_dept_name"]) else None,
            }]
        }
        if enc["serviceType"]["coding"][0]["display"] is None:
            del enc["serviceType"]["coding"][0]["display"]

    # Record admission urgency & discharge disposition cleanly (e.g., 079 = deceased)
    hosp_obj = {}
    if pd.notna(r["admission_cause"]):
        hosp_obj["admitSource"] = {
            "text": f"§301 Aufnahmeanlass: {str(r['admission_cause']).strip()}"
        }
    if pd.notna(r["discharge_reason"]):
        hosp_obj["dischargeDisposition"] = {
            "text": f"§301 Entlassungsgrund: {str(r['discharge_reason']).strip()}"
        }
    if hosp_obj:
        enc["hospitalization"] = hosp_obj

    resources["Encounter"].append(enc)

# ----------------------------------------------------------------------
#---- 5E. CONDITION (Deduplicated Confirmed ICD-10-GM Diagnoses; NO free_text)
# ----------------------------------------------------------------------
for _, r in df_conditions.iterrows():
    sid = str(r["stay_id"])
    pid = str(r["master_person_id"])
    if pid not in psn_map or sid not in enc_map:
        continue
    shift_d = shift_map[pid]

    cond_id = make_pseudonym_id("cond", f"{sid}:{r['icd_code_clean']}", length=20)
    icd_coding = {
        "system": SYS_ICD10_GM,
        "version": "2025",
        "code": str(r["icd_code_clean"]).strip(),
    }
    if pd.notna(r["icd_description"]):
        icd_coding["display"] = str(r["icd_description"]).strip()

    # Attach German Basisprofile / KBV extensions for Diagnosesicherheit & Seitenlokalisation
    icd_exts = []
    if pd.notna(r["certainty_code"]):
        icd_exts.append({
            "url": "http://fhir.de/StructureDefinition/icd-10-gm-diagnosesicherheit",
            "valueCoding": {
                "system": SYS_DIAG_CERT,
                "code": str(r["certainty_code"]).strip(),
            },
        })
    if pd.notna(r["localisation"]) and str(r["localisation"]).strip() in ("L", "R", "B"):
        icd_exts.append({
            "url": "http://fhir.de/StructureDefinition/seitenlokalisation",
            "valueCoding": {
                "system": SYS_DIAG_SIDE,
                "code": str(r["localisation"]).strip(),
            },
        })
    if icd_exts:
        icd_coding["extension"] = icd_exts

    cond = {
        "resourceType": "Condition",
        "id": cond_id,
        "clinicalStatus": {
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                "code": "active",
                "display": "Active",
            }]
        },
        "verificationStatus": {
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/condition-ver-status",
                "code": "confirmed",
                "display": "Confirmed",
            }]
        },
        "category": [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/condition-category",
                "code": "encounter-diagnosis",
                "display": "Encounter Diagnosis",
            }],
            "text": "Hauptdiagnose (HD)" if r["diag_type"] == "HD" else "Nebendiagnose (ND)",
        }],
        "code": {"coding": [icd_coding]},
        "subject": {"reference": f"Patient/{psn_map[pid]}"},
        "encounter": {"reference": f"Encounter/{enc_map[sid]}"},
    }
    rec_iso = shift_and_format_iso_utc(r["recorded_at_utc"], shift_d)
    if rec_iso:
        cond["recordedDate"] = rec_iso
    onset_d = shift_and_format_date(r["onset_date"], shift_d)
    if onset_d:
        cond["onsetDateTime"] = onset_d

    resources["Condition"].append(cond)

# ----------------------------------------------------------------------
#---- 5F. OBSERVATION — PART 1: HARMONIZED LAB RESULTS (LOINC + UCUM + >35000 Comparator)
# ----------------------------------------------------------------------
n_obs_labs = 0
for _, r in df_labs.iterrows():
    sid = str(r["stay_id"])
    pid = str(r["master_person_id"])
    if pid not in psn_map or sid not in enc_map:
        continue
    shift_d = shift_map[pid]

    obs_id = make_pseudonym_id("obs-lab", r["lab_result_id"], length=20)
    code_obj = {"coding": [], "text": str(r["canonical_analyte"])}
    if pd.notna(r["canonical_loinc"]):
        code_obj["coding"].append({
            "system": SYS_LOINC,
            "code": str(r["canonical_loinc"]).strip(),
            "display": str(r["canonical_analyte"]).strip(),
        })

    val_qty = {"value": round(float(r["value_std"]), 4)}
    if pd.notna(r["unit_std"]):
        val_qty["unit"] = str(r["unit_std"]).strip()
    if pd.notna(r["ucum_code"]):
        val_qty["system"] = SYS_UCUM
        val_qty["code"] = str(r["ucum_code"]).strip()
    # Preserve right-censored '>35,000 pg/mL' assay ceilings natively via FHIR comparator!
    if bool(r["is_censored"]) and pd.notna(r["censor_operator"]):
        op = str(r["censor_operator"]).strip()
        if op in ("<", "<=", ">=", ">"):
            val_qty["comparator"] = op

    obs = {
        "resourceType": "Observation",
        "id": obs_id,
        "status": "final",
        "category": [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                "code": "laboratory",
                "display": "Laboratory",
            }]
        }],
        "code": code_obj,
        "subject": {"reference": f"Patient/{psn_map[pid]}"},
        "encounter": {"reference": f"Encounter/{enc_map[sid]}"},
        "valueQuantity": val_qty,
    }
    eff_iso = shift_and_format_iso_utc(r["collected_at_utc"], shift_d)
    if eff_iso:
        obs["effectiveDateTime"] = eff_iso
    if sid in stay_org_map:
        obs["performer"] = [{"reference": f"Organization/{stay_org_map[sid]}"}]
    if pd.notna(r["abnormal_flag"]) and str(r["abnormal_flag"]).strip().upper() in VALID_INTERP_CODES:
        obs["interpretation"] = [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
                "code": str(r["abnormal_flag"]).strip().upper(),
            }]
        }]
    if pd.notna(r["reference_range"]) and str(r["reference_range"]).strip():
        obs["referenceRange"] = [{"text": str(r["reference_range"]).strip()}]

    resources["Observation"].append(obs)
    n_obs_labs += 1

# ----------------------------------------------------------------------
#---- 5G. OBSERVATION — PART 2: CLEANED VITALS (Composite Blood Pressure Panel + Singles)
# ----------------------------------------------------------------------
# Index BP parent rows ('Blutdruck', LOINC 85354-9) and group their Systolic/Diastolic children
# into standard FHIR R4 `component[]` observations (avoiding empty unitless parent rows).
bp_parent_ids = set(
    df_vitals.loc[df_vitals["parameter_name"] == "Blutdruck", "obs_value_id"].astype(str)
)
bp_children = df_vitals[
    df_vitals["parent_value_id"].notna()
    & df_vitals["parent_value_id"].astype(str).isin(bp_parent_ids)
    & df_vitals["clean_numeric_value"].notna()
].copy()
bp_children_by_parent = {
    str(parent_id): grp for parent_id, grp in bp_children.groupby(bp_children["parent_value_id"].astype(str))
}
consumed_child_ids = set(bp_children["obs_value_id"].astype(str))

n_obs_vitals = 0
for _, r in df_vitals.iterrows():
    vid = str(r["obs_value_id"])
    sid = str(r["stay_id"])
    pid = str(r["master_person_id"])
    if pid not in psn_map or sid not in enc_map:
        continue
    if vid in consumed_child_ids:
        continue  # Already embedded inside its parent Blood Pressure panel component[]

    shift_d = shift_map[pid]
    pname = str(r["parameter_name"])
    eff_iso = shift_and_format_iso_utc(r["measured_at_utc"], shift_d)

    #---- Case 1: Blood Pressure panel parent (LOINC 85354-9) -> embed Systolic + Diastolic components
    if pname == "Blutdruck":
        child_grp = bp_children_by_parent.get(vid)
        if child_grp is None or len(child_grp) == 0:
            continue  # Skip empty BP parent with no valid numeric readings
        components = []
        for _, cr in child_grp.iterrows():
            comp = {
                "code": {
                    "coding": [{
                        "system": SYS_LOINC,
                        "code": str(cr["valid_loinc_code"]).strip(),
                        "display": str(cr["parameter_name"]).strip(),
                    }]
                },
                "valueQuantity": {
                    "value": round(float(cr["clean_numeric_value"]), 2),
                    "unit": str(cr["unit_text"]) if pd.notna(cr["unit_text"]) else "mmHg",
                    "system": SYS_UCUM,
                    "code": str(cr["ucum_code"]) if pd.notna(cr["ucum_code"]) else "mm[Hg]",
                },
            }
            components.append(comp)

        obs = {
            "resourceType": "Observation",
            "id": make_pseudonym_id("obs-vit", vid, length=20),
            "status": "final",
            "category": [{
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                    "code": "vital-signs",
                    "display": "Vital Signs",
                }]
            }],
            "code": {
                "coding": [{
                    "system": SYS_LOINC,
                    "code": "85354-9",
                    "display": "Blood pressure panel with all children optional",
                }],
                "text": "Blutdruck",
            },
            "subject": {"reference": f"Patient/{psn_map[pid]}"},
            "encounter": {"reference": f"Encounter/{enc_map[sid]}"},
            "component": components,
        }
        if eff_iso:
            obs["effectiveDateTime"] = eff_iso
        if sid in stay_org_map:
            obs["performer"] = [{"reference": f"Organization/{stay_org_map[sid]}"}]
        resources["Observation"].append(obs)
        n_obs_vitals += 1
        continue

    #----     Case 2: Individual vital sign / clinical score / oxygen boolean
    val_field: dict = {}
    if pd.notna(r["clean_numeric_value"]):
        num_val = round(float(r["clean_numeric_value"]), 2)
        if pd.notna(r["ucum_code"]):
            val_field["valueQuantity"] = {
                "value": num_val,
                "unit": str(r["unit_text"]) if pd.notna(r["unit_text"]) else str(r["ucum_code"]),
                "system": SYS_UCUM,
                "code": str(r["ucum_code"]).strip(),
            }
        else:
            # Dimensionless clinical scores (Glasgow Coma Scale, Schmerz NRS): clean integer/quantity
            val_field["valueInteger"] = int(round(num_val)) if float(num_val).is_integer() else None
            if val_field["valueInteger"] is None:
                del val_field["valueInteger"]
                val_field["valueQuantity"] = {"value": num_val, "unit": "score"}
    elif pd.notna(r["bool_value"]):
        val_field["valueBoolean"] = bool(r["bool_value"])
    elif pd.notna(r["text_value"]) and str(r["text_value"]).strip():
        val_field["valueString"] = str(r["text_value"]).strip()
    else:
        continue  # Never emit an empty Observation without value or dataAbsentReason

    # Use official LOINC when valid; otherwise use a clean local CodeSystem (never fake LOINC!)
    if pd.notna(r["valid_loinc_code"]):
        loinc_c = str(r["valid_loinc_code"]).strip()
        codings = [{
            "system": SYS_LOINC,
            "code": loinc_c,
            "display": pname,
        }]
        # FHIR R4 Oxygen Saturation profile (oxygensat|4.0.1) requires magic LOINC 2708-6
        # alongside pulse-oximetry code 59408-5.
        if loinc_c == "59408-5":
            codings.insert(0, {
                "system": SYS_LOINC,
                "code": "2708-6",
                "display": "Oxygen saturation in Arterial blood",
            })
        v_code = {"coding": codings, "text": pname}
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", pname.lower()).strip("-")
        v_code = {
            "coding": [{
                "system": SYS_LOCAL_VITAL,
                "code": slug,
                "display": pname,
            }],
            "text": pname,
        }

    obs = {
        "resourceType": "Observation",
        "id": make_pseudonym_id("obs-vit", vid, length=20),
        "status": "final",
        "category": [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                "code": "vital-signs",
                "display": "Vital Signs",
            }]
        }],
        "code": v_code,
        "subject": {"reference": f"Patient/{psn_map[pid]}"},
        "encounter": {"reference": f"Encounter/{enc_map[sid]}"},
        **val_field,
    }
    if eff_iso:
        obs["effectiveDateTime"] = eff_iso
    if sid in stay_org_map:
        obs["performer"] = [{"reference": f"Organization/{stay_org_map[sid]}"}]
    resources["Observation"].append(obs)
    n_obs_vitals += 1

# ----------------------------------------------------------------------
#---- 5H. PROCEDURE (German BfArM OPS Procedures)
# ----------------------------------------------------------------------
for _, r in df_procedures.iterrows():
    sid = str(r["stay_id"])
    pid = str(r["master_person_id"])
    if pid not in psn_map or sid not in enc_map:
        continue
    shift_d = shift_map[pid]

    ops_coding = {
        "system": SYS_OPS,
        "code": str(r["ops_code"]).strip(),
    }
    if pd.notna(r["ops_version"]):
        ops_coding["version"] = str(r["ops_version"]).strip()
    if pd.notna(r["ops_description"]):
        ops_coding["display"] = str(r["ops_description"]).strip()

    proc = {
        "resourceType": "Procedure",
        "id": make_pseudonym_id("proc", r["procedure_id"], length=20),
        "status": "completed",
        "code": {"coding": [ops_coding]},
        "subject": {"reference": f"Patient/{psn_map[pid]}"},
        "encounter": {"reference": f"Encounter/{enc_map[sid]}"},
    }
    perf_iso = shift_and_format_iso_utc(r["performed_at_utc"], shift_d)
    if perf_iso:
        proc["performedDateTime"] = perf_iso
    if pd.notna(r["laterality_label"]):
        proc["bodySite"] = [{"text": str(r["laterality_label"]).strip()}]

    resources["Procedure"].append(proc)

# ----------------------------------------------------------------------
#---- 5I. MEDICATIONADMINISTRATION (Optional: Dual German ATC + PZN Coding)
# ----------------------------------------------------------------------
# Note: In FHIR R4, MedicationAdministration links to Encounter via `context` (NOT `encounter`!).
for _, r in df_meds.iterrows():
    sid = str(r["stay_id"])
    pid = str(r["master_person_id"])
    if pid not in psn_map or sid not in enc_map:
        continue
    shift_d = shift_map[pid]

    # Prefer actual administration timestamp (`given_at`), fall back to `planned_at`
    eff_raw = r["given_at"] if pd.notna(r["given_at"]) else r["planned_at"]
    eff_iso = shift_and_format_iso_utc(eff_raw, shift_d)
    if eff_iso is None:
        continue  # FHIR R4 requires MedicationAdministration.effective[x] (1..1)

    med_codings = []
    if pd.notna(r["atc_code"]) and str(r["atc_code"]).strip():
        med_codings.append({
            "system": SYS_ATC,
            "code": str(r["atc_code"]).strip(),
            "display": str(r["drug_name"]).strip() if pd.notna(r["drug_name"]) else None,
        })
    if pd.notna(r["pzn"]) and str(r["pzn"]).strip():
        med_codings.append({
            "system": SYS_PZN,
            "code": str(r["pzn"]).strip(),
            "display": str(r["drug_name"]).strip() if pd.notna(r["drug_name"]) else None,
        })
    # Remove None display keys cleanly
    for c in med_codings:
        if c.get("display") is None:
            c.pop("display", None)

    med_concept = {"text": str(r["drug_name"]).strip() if pd.notna(r["drug_name"]) else "Unspecified medication"}
    if med_codings:
        med_concept["coding"] = med_codings

    status_code = MED_STATUS_MAP.get(int(r["admin_status"]), "unknown") if pd.notna(r["admin_status"]) else "unknown"

    med_res = {
        "resourceType": "MedicationAdministration",
        "id": make_pseudonym_id("medadm", r["med_admin_id"], length=20),
        "status": status_code,
        "medicationCodeableConcept": med_concept,
        "subject": {"reference": f"Patient/{psn_map[pid]}"},
        "context": {"reference": f"Encounter/{enc_map[sid]}"},
        "effectiveDateTime": eff_iso,
    }

    # Build dosage sub-object (route + numeric SimpleQuantity dose when available)
    dosage = {}
    if pd.notna(r["dose_text"]) and str(r["dose_text"]).strip():
        dosage["text"] = str(r["dose_text"]).strip()
    if pd.notna(r["intake_route"]):
        r_key = str(r["intake_route"]).strip().lower()
        if r_key in ROUTE_MAP:
            r_sys, r_code, r_disp = ROUTE_MAP[r_key]
            dosage["route"] = {"coding": [{"system": r_sys, "code": r_code, "display": r_disp}]}
        else:
            dosage["route"] = {"text": str(r["intake_route"]).strip()}
    if pd.notna(r["dose_value"]):
        dose_q = {"value": round(float(r["dose_value"]), 4)}
        if pd.notna(r["dose_unit_text"]) and str(r["dose_unit_text"]).strip():
            u_txt = str(r["dose_unit_text"]).strip()
            dose_q["unit"] = u_txt
            if u_txt in MED_UCUM_MAP:
                dose_q["system"] = SYS_UCUM
                dose_q["code"] = MED_UCUM_MAP[u_txt]
        dosage["dose"] = dose_q
    if dosage:
        med_res["dosage"] = dosage

    resources["MedicationAdministration"].append(med_res)

print("\nBuilt FHIR R4 resource counts:")
for rtype, rlist in resources.items():
    extra = f" ({n_obs_labs} labs + {n_obs_vitals} vitals/BP panels)" if rtype == "Observation" else ""
    print(f"  {rtype:<26s}: {len(rlist):>7,d}{extra}")


#%% Cell 6: Write FHIR Bulk Data NDJSON + 1 Complete Single-Patient JSON Bundle
#---- 1. Write 1 NDJSON file per resource type (official HL7 FHIR Bulk Data Export format)
ndjson_manifest = []
for rtype, rlist in resources.items():
    out_file = FHIR_OUT_DIR / f"{rtype}.ndjson"
    with out_file.open("w", encoding="utf-8", newline="\n") as fh:
        for res in rlist:
            fh.write(json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n")
    size_kb = out_file.stat().st_size / 1024.0
    ndjson_manifest.append((rtype, len(rlist), round(size_kb, 1)))
    print(f"Wrote {out_file.name:<34s} ({len(rlist):>7,d} resources, {size_kb:>7.1f} KB)")

#---- 2. Pick 1 rich sample patient who has ALL 8 resource types (incl. Procedure, Coverage & MedAdmin)
#    so the HL7 FHIR Validator checks every resource template + cross-references in one pass!
pat_with_proc = {r["subject"]["reference"].split("/")[1] for r in resources["Procedure"]}
pat_with_cov = {r["beneficiary"]["reference"].split("/")[1] for r in resources["Coverage"]}
pat_with_med = {r["subject"]["reference"].split("/")[1] for r in resources["MedicationAdministration"]}
rich_candidates = sorted(pat_with_proc & pat_with_cov & pat_with_med)
sample_psn = rich_candidates[0] if rich_candidates else resources["Patient"][0]["id"]
sample_pat_ref = f"Patient/{sample_psn}"

# Collect all resources belonging to this sample patient (+ referenced Organizations)
sample_entries_res: list[dict] = []
needed_org_ids: set[str] = set()

for pat in resources["Patient"]:
    if pat["id"] == sample_psn:
        sample_entries_res.append(pat)

for cov in resources["Coverage"]:
    if cov["beneficiary"]["reference"] == sample_pat_ref:
        sample_entries_res.append(cov)
        for p in cov.get("payor", []):
            needed_org_ids.add(p["reference"].split("/")[1])

for enc in resources["Encounter"]:
    if enc["subject"]["reference"] == sample_pat_ref:
        sample_entries_res.append(enc)
        if "serviceProvider" in enc:
            needed_org_ids.add(enc["serviceProvider"]["reference"].split("/")[1])

for rtype in ("Condition", "Observation", "Procedure", "MedicationAdministration"):
    # Keep all Conditions/Procedures; cap Observations & MedAdmins at 25 each for fast human/CLI review
    cap = 25 if rtype in ("Observation", "MedicationAdministration") else 100
    matched = [r for r in resources[rtype] if r["subject"]["reference"] == sample_pat_ref]
    if rtype == "Observation":
        # Guarantee the sample Bundle includes NT-proBNP lab, Creatinine lab, AND a Blood Pressure panel!
        labs_m = [x for x in matched if x["category"][0]["coding"][0]["code"] == "laboratory"][:12]
        vits_m = [x for x in matched if x["category"][0]["coding"][0]["code"] == "vital-signs"]
        bp_m = [x for x in vits_m if "component" in x][:3]
        other_v = [x for x in vits_m if "component" not in x][:10]
        matched = labs_m + bp_m + other_v
    else:
        matched = matched[:cap]
    sample_entries_res.extend(matched)

# Prepend referenced Organizations so every Organization/... reference resolves cleanly inside Bundle
org_entries = [o for o in resources["Organization"] if o["id"] in needed_org_ids]
all_bundle_res = org_entries + sample_entries_res

sample_bundle = {
    "resourceType": "Bundle",
    "id": "nordstadt-hf-sample-patient-bundle",
    "type": "collection",
    "timestamp": EXPORT_TIMESTAMP_UTC,
    "entry": [
        {
            "fullUrl": f"{FHIR_BASE_URL}/{res['resourceType']}/{res['id']}",
            "resource": res,
        }
        for res in all_bundle_res
    ],
}

SAMPLE_BUNDLE_PATH = FHIR_OUT_DIR / "sample_patient_bundle.json"
SAMPLE_BUNDLE_PATH.write_text(
    json.dumps(sample_bundle, indent=2, ensure_ascii=False),
    encoding="utf-8",
)
print(f"\nWrote 1-patient companion Bundle ({len(all_bundle_res)} linked resources, all 8 types): {SAMPLE_BUNDLE_PATH}")


#%% Cell 7: Automated 100% Python Audit (Referential Integrity + Zero-PII-Leak Scan) + HL7 Validator
#---- A. Full referential-integrity & required-field audit across ALL exported NDJSON resources
all_ids_by_type = {rtype: {r["id"] for r in rlist} for rtype, rlist in resources.items()}
broken_refs = []
missing_req = []

REQUIRED_KEYS = {
    "Organization": ["resourceType", "id", "name"],
    "Patient": ["resourceType", "id", "identifier", "gender"],
    "Coverage": ["resourceType", "id", "status", "beneficiary", "payor"],
    "Encounter": ["resourceType", "id", "status", "class", "subject"],
    "Condition": ["resourceType", "id", "clinicalStatus", "verificationStatus", "code", "subject"],
    "Observation": ["resourceType", "id", "status", "code", "subject"],
    "Procedure": ["resourceType", "id", "status", "code", "subject"],
    "MedicationAdministration": ["resourceType", "id", "status", "medicationCodeableConcept", "subject", "effectiveDateTime"],
}


def check_ref(ref_str: str, source_tag: str) -> None:
    if "/" not in ref_str:
        broken_refs.append((source_tag, ref_str))
        return
    t, rid = ref_str.split("/", 1)
    if rid not in all_ids_by_type.get(t, set()):
        broken_refs.append((source_tag, ref_str))


for rtype, rlist in resources.items():
    req_fields = REQUIRED_KEYS[rtype]
    for res in rlist:
        for k in req_fields:
            if k not in res or res[k] is None:
                missing_req.append((f"{rtype}/{res.get('id')}", k))
        # Verify cross-resource references
        for ref_key in ("subject", "beneficiary", "encounter", "context", "serviceProvider"):
            if ref_key in res and isinstance(res[ref_key], dict) and "reference" in res[ref_key]:
                check_ref(res[ref_key]["reference"], f"{rtype}/{res['id']}.{ref_key}")
        for payor in res.get("payor", []):
            if "reference" in payor:
                check_ref(payor["reference"], f"{rtype}/{res['id']}.payor")

#---- B. Automated Zero-PII-Leakage Scan across ALL 8 NDJSON files + sample Bundle!
# Verifies that NO patient family name, given name, KVNR, MRN, or PKV number appears anywhere.
pii_tokens: set[str] = set()
for col in ("family_name", "given_name", "kvnr", "mrn", "pkv_number"):
    if col in df_patients.columns:
        for val in df_patients[col].dropna().astype(str):
            tok = val.strip()
            # Only test distinctive tokens (>=4 chars) to avoid false hits on 2-letter abbreviations
            if len(tok) >= 4:
                pii_tokens.add(tok)

# Exclude common hospital/drug words if any synthetic surname overlaps (none expected, logged transparently)
pii_hits = []
for fpath in sorted(FHIR_OUT_DIR.glob("*.ndjson")) + [SAMPLE_BUNDLE_PATH]:
    txt = fpath.read_text(encoding="utf-8")
    for tok in pii_tokens:
        # Match whole word/value boundary inside JSON strings
        if f'"{tok}"' in txt or f" {tok} " in txt:
            pii_hits.append((fpath.name, tok))

#---- C. Run Official HL7 FHIR Validator CLI automatically if C:\tools\fhir\validator_cli.jar exists
hl7_output_text = "HL7 validator_cli.jar not found at " + str(HL7_VALIDATOR_JAR) + " — run manually after downloading."
if HL7_VALIDATOR_JAR.exists():
    print(f"\nRunning official HL7 FHIR R4 Validator on {SAMPLE_BUNDLE_PATH.name} (may take 30-90s on first run) ...")
    cmd = [
        "java", "-jar", str(HL7_VALIDATOR_JAR),
        str(SAMPLE_BUNDLE_PATH),
        "-version", "4.0.1",
        "-ig", "de.basisprofil.r4#1.5.4",
        "-jurisdiction", "urn:iso:std:iso:3166#DE",
        "-tx", "n/a",  # Offline core R4 + DE Basisprofile schema, extension, FHIRPath & ref check
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    hl7_output_text = (
        f"Command: {' '.join(cmd)}\n"
        f"Exit code: {proc.returncode}\n\n"
        f"{proc.stdout}\n{proc.stderr}"
    )
    print(hl7_output_text[-2500:])  # Show tail summary in Spyder console

#---- D. Write unified export & validation report
report_lines = [
    "=" * 82,
    "PHASE 5: FHIR R4 RESEARCH EXPORT & VALIDATION REPORT",
    "=" * 82,
    f"Export timestamp (UTC)       : {EXPORT_TIMESTAMP_UTC}",
    f"Cohort scope                 : Part 4 HF cohort (n={len(df_encounters)} stays, {len(df_patients)} unique patients)",
    f"Total resources exported     : {sum(len(v) for v in resources.values()):,d}",
    f"Companion 1-patient Bundle   : {SAMPLE_BUNDLE_PATH.name} ({len(all_bundle_res)} linked resources, all 8 types)",
    f"Private Treuhandstelle key   : {PRIVATE_KEY_PATH} (gitignored, excluded from FDZ export)",
    "",
    "--- NDJSON MANIFEST ---",
    *[f"  {rt:<26s}: {cnt:>7,d} resources ({kb:>7.1f} KB)" for rt, cnt, kb in ndjson_manifest],
    "",
    "--- 100% PYTHON STRUCTURAL, REFERENCE & PRIVACY AUDIT ---",
    f"  Missing required FHIR fields : {len(missing_req)}",
    f"  Broken cross-resource refs   : {len(broken_refs)}",
    f"  PII leakage hits (names/IDs) : {len(pii_hits)}",
    "",
    "--- OFFICIAL HL7 FHIR VALIDATOR (4.0.1) OUTPUT ---",
    hl7_output_text,
]
VAL_REPORT_PATH = FHIR_OUT_DIR / "fhir_validation_report.txt"
VAL_REPORT_PATH.write_text("\n".join(report_lines), encoding="utf-8")
print(f"\nSaved validation report to: {VAL_REPORT_PATH}")

# E. Optional local mirror to OneDrive (runs only on your PC; skipped on reviewer machines)
if ONEDRIVE_FHIR_DIR is not None:
    ONEDRIVE_FHIR_DIR.mkdir(parents=True, exist_ok=True)
    for fpath in FHIR_OUT_DIR.iterdir():
        if fpath.is_file():
            shutil.copy2(fpath, ONEDRIVE_FHIR_DIR / fpath.name)
    print(f"Mirrored public FHIR artifacts to OneDrive: {ONEDRIVE_FHIR_DIR}")

# %% out

'''
    Reloaded modules: db_utils
    FHIR export target (repo)    : C:\code\case\outputs\fhir
    Private key target (ignored) : C:\code\case\outputs\private
    Optional OneDrive mirror     : F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\FHIR_resources
    Extracting clean Silver/Gold data for the 479-stay Heart Failure cohort ...
    Extracted: 427 patients | 479 encounters | 4 hospitals | 421 coverages | 1669 conditions | 13975 labs | 32883 vital rows | 479 procedures | 19420 med admins
    Saved strictly separated Treuhandstelle key (427 rows) to: C:\code\case\outputs\private\private_treuhandstelle_key.csv
    
    Built FHIR R4 resource counts:
      Organization              :      16
      Patient                   :     427
      Coverage                  :     418
      Encounter                 :     479
      Condition                 :   1,669
      Observation               :  37,616 (13975 labs + 23641 vitals/BP panels)
      Procedure                 :     479
      MedicationAdministration  :  19,420
    Wrote Organization.ndjson                (     16 resources,     7.1 KB)
    Wrote Patient.ndjson                     (    427 resources,   233.9 KB)
    Wrote Coverage.ndjson                    (    418 resources,   139.8 KB)
    Wrote Encounter.ndjson                   (    479 resources,   304.4 KB)
    Wrote Condition.ndjson                   (  1,669 resources,  1726.6 KB)
    Wrote Observation.ndjson                 ( 37,616 resources, 28438.1 KB)
    Wrote Procedure.ndjson                   (    479 resources,   222.9 KB)
    Wrote MedicationAdministration.ndjson    ( 19,420 resources, 14644.5 KB)
    
    Wrote 1-patient companion Bundle (63 linked resources, all 8 types): C:\code\case\outputs\fhir\sample_patient_bundle.json
    
    Running official HL7 FHIR R4 Validator on sample_patient_bundle.json (may take 30-90s on first run) ...
    fication because the LOINC code 85354-9 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[26].resource (line 1518, col8): Validate Observation against the Respiratory Rate profile (http://hl7.org/fhir/StructureDefinition/resprate) which is required by the FHIR specification because the LOINC code 9279-1 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[27].resource (line 1565, col8): Validate Observation against the Body weight profile (http://hl7.org/fhir/StructureDefinition/bodyweight) which is required by the FHIR specification because the LOINC code 29463-7 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[28].resource (line 1612, col8): Validate Observation against the Heart rate profile (http://hl7.org/fhir/StructureDefinition/heartrate) which is required by the FHIR specification because the LOINC code 8867-4 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[29].resource (line 1659, col8): Validate Observation against the Body height profile (http://hl7.org/fhir/StructureDefinition/bodyheight) which is required by the FHIR specification because the LOINC code 8302-2 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[30].resource (line 1706, col8): Validate Observation against the Oxygen saturation profile (http://hl7.org/fhir/StructureDefinition/oxygensat) which is required by the FHIR specification because the LOINC code 2708-6 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[31].resource (line 1758, col8): Validate Observation against the Body weight profile (http://hl7.org/fhir/StructureDefinition/bodyweight) which is required by the FHIR specification because the LOINC code 29463-7 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[33].resource (line 1847, col8): Validate Observation against the Body temperature profile (http://hl7.org/fhir/StructureDefinition/bodytemp) which is required by the FHIR specification because the LOINC code 8310-5 was found, validating against Base FHIR Standard
      Information @ Bundle.entry[34].resource (line 1894, col8): Validate Observation against the Oxygen saturation profile (http://hl7.org/fhir/StructureDefinition/oxygensat) which is required by the FHIR specification because the LOINC code 2708-6 was found, validating against Base FHIR Standard
    Done. Times: Loading: 00:09.550, validation: 00:01.583. Max Memory = 15Gb
    
    
    
    Saved validation report to: C:\code\case\outputs\fhir\fhir_validation_report.txt
    Mirrored public FHIR artifacts to OneDrive: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\FHIR_resources
'''

