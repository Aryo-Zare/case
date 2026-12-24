# Klinikgruppe Nordstadt — Clinical Data Platform, BI Monthly Report, Heart Failure Research & FHIR R4 Export

<p align="left">
  <img src="https://img.shields.io/badge/PostgreSQL-19-336791?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL 19" />
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/SQLAlchemy-2.0-D71F00?style=for-the-badge&logo=sqlalchemy&logoColor=white" alt="SQLAlchemy" />
  <img src="https://img.shields.io/badge/Streamlit-BI%20Prototype-FF4B4B?style=for-the-badge&logo=streamlit&logoColor=white" alt="Streamlit" />
  <img src="https://img.shields.io/badge/HL7%20FHIR-R4%20(0%20Errors)-E04006?style=for-the-badge" alt="HL7 FHIR R4 Validated" />
</p>

End-to-end analytical data platform integrating four uncleaned Avelios microservice databases (`registry_db`, `clinical_db`, `observation_db`, `finance_db`) into a governed **Medallion Architecture** (**Bronze → Silver → Gold**) in **PostgreSQL 19**, powering:

1. **Cross-Microservice Integration & Data Quality Governance** (10 cleaned `silver.*` tables + 28 automated SQL DQ checks)
2. **Executive BI Standard-Monatsbericht** (additive `gold.v_monthly_bi_kpis`, interactive Streamlit app, offline HTML report, and 3 vector charts)
3. **Cardiology Heart Failure Register & NT-proBNP Outcomes Study** (`n = 479` stays / `427` patients; patient-clustered Log-LOS OLS, 30-day readmission logistic regression, 7 sensitivity specifications, and 4 vector charts)
4. **Pseudonymized Native FHIR R4 Research Export** (`60,524` resources across all 8 mandatory + optional resource types, validated with **0 errors** via the official HL7 FHIR Validator + German Basisprofile `de.basisprofil.r4#1.5.4`)

---

## Architecture & How PostgreSQL Is Executed

Rather than embedding raw SQL strings inside Python or requiring manual execution in `pgAdmin`, this project uses a **SQL-first, Python-orchestrated workflow**:

```text
  4 Avelios Microservice CSVs (37 raw tables, 2025-01 to 2026-09)
               │
               ▼  src/00_load_bronze.py (DDL + PostgreSQL COPY)
  ┌──────────────────────────────────────────────────────────┐
  │  BRONZE  (bronze_registry, _clinical, _observation, _fin)│
  └────────────┬─────────────────────────────┬───────────────┘
               │ src/01_dq_audit.py          │ src/02_build_silver.py
               ▼ (28 read-only SQL checks)   ▼ (sql/01 + 02_silver*.sql)
  ┌──────────────────────────────────────────────────────────┐
  │  SILVER  (10 integrated, harmonized, deduplicated tables)│
  └────────────┬─────────────────────────────┬───────────────┘
               │ src/03_build_gold_bi.py     │ src/04a_hf_cohort_build.py
               ▼ (sql/03_gold_monthly_bi)    ▼ (sql/04_hf_cohort.sql)
  ┌──────────────────────────┐   ┌───────────────────────────┐
  │  GOLD BI (Billing Grain) │   │ GOLD RESEARCH (Stay Grain)│
  │  gold.v_monthly_bi_kpis  │   │ gold.fact_hf_research_coh │
  └────────────┬─────────────┘   └──────────┬───────────┬────┘
               │                            │           │
               ▼                            ▼           ▼
   Streamlit App + HTML + SVG     Stats Models & SVG   FHIR R4 NDJSON +
   (03b_bi_charts.py, app/)       (04b_hf_analysis)    Bundle (05_fhir_export)
```

* **Pure SQL files (`sql/*.sql`)** hold all database transformations and DQ checks in named blocks (`-- %% block_name`), preserving clean SQL syntax highlighting and version control.
* **Central helper (`src/db_utils.py`)** parses those SQL blocks and executes them indirectly against **PostgreSQL 19** via **SQLAlchemy (`psycopg2`)** inside managed transactions (`engine.begin()`).
* **Python scripts (`src/00_*.py` – `src/05_*.py`)** orchestrate execution order, inspect outputs as Pandas DataFrames, run statistical models (`statsmodels`/`scipy`), render vector visuals (`matplotlib`/`plotly`), and serialize/validate FHIR R4 JSON.
* **Machine-independent outputs:** Every script writes to `<repo>/outputs/` by default, with an optional privacy-guarded `mirror_to_onedrive()` helper that silently no-ops on any other machine.

---



## Prerequisites & Environment Setup

### 1. Software Requirements
* **PostgreSQL 19** *(developed and tested on PostgreSQL 19; standard SQL used here is also compatible with PostgreSQL 15+)*
* **Python 3.11+** (Conda or standard `venv`)
* **Java 17+ (Eclipse Temurin OpenJDK 21 recommended)** — *optional, required only to re-run the official HL7 FHIR Validator CLI in Step 8*

### 2. Create the Target PostgreSQL Database
Create an empty database named `avelios_case` (via `pgAdmin` or `psql`):

```sql
CREATE DATABASE avelios_case;
```

### 3. Install Python Dependencies
Choose **one** of the two methods below:

* **Option A — Exact Conda environment (Windows, matches development environment):**
  ```bash
  conda env create -f environment.yaml
  conda activate env_3
  ```
* **Option B — Lightweight cross-platform `pip` install (Windows / macOS / Linux):**
  ```bash
  python -m venv .venv
  # Windows PowerShell: .venv\Scripts\Activate.ps1   |   macOS/Linux: source .venv/bin/activate
  pip install -r requirements.txt
  ```

### 4. Configure Paths & Database Credentials (For Reviewers on a Fresh Machine)
Place Avelios's extracted `candidate_package/` folder (containing `schema/` and `data/`) at `data/candidate_package/` — **or** override the defaults in `src/db_utils.py` via session environment variables (see `.env.example` for all supported keys).

Run these lines in your terminal session before executing Step 1 (no code edits required):

```powershell
# Windows PowerShell (adjust port 5432/5433 and password to match your local PostgreSQL instance)
$env:AVELIOS_DB_URL      = "postgresql+psycopg2://postgres:YOUR_PASSWORD@localhost:5432/avelios_case"
$env:AVELIOS_DATA_DIR    = "C:\path\to\candidate_package"
$env:FHIR_PSEUDONYM_SALT = "your-project-specific-secret-salt"
```

```bash
# macOS / Linux (Bash/Zsh)
export AVELIOS_DB_URL="postgresql+psycopg2://postgres:YOUR_PASSWORD@localhost:5432/avelios_case"
export AVELIOS_DATA_DIR="/path/to/candidate_package"
export FHIR_PSEUDONYM_SALT="your-project-specific-secret-salt"
```

### 5. Optional: Install Java 21 & Official HL7 FHIR Validator CLI (for Step 8)
To reproduce the official HL7 FHIR R4.0.1 + German Basisprofile validation locally:

```powershell
# 1. Install Eclipse Temurin OpenJDK 21 (Windows; on macOS use `brew install --cask temurin@21`)
winget install -e --id EclipseAdoptium.Temurin.21.JRE

# 2. Restart terminal, verify Java, and download official HL7 validator_cli.jar (~196 MB) outside the repo
java -version
New-Item -ItemType Directory -Force -Path C:\tools\fhir | Out-Null
Invoke-WebRequest -Uri "[https://github.com/hapifhir/org.hl7.fhir.core/releases/latest/download/validator_cli.jar](https://github.com/hapifhir/org.hl7.fhir.core/releases/latest/download/validator_cli.jar)" -OutFile "C:\tools\fhir\validator_cli.jar"
```

*(If `C:\tools\fhir\validator_cli.jar` is absent, `05_fhir_export.py` still exports all 60,524 FHIR resources and completes the 100% Python structural, referential-integrity, and zero-PII-leakage audit cleanly.)*

---

## Execution Order (End-to-End Reproduction)

Run the pipeline in sequence from the repository root (`C:\code\case`):

| Step | Script / Command | Purpose | Key Outputs Generated in `outputs/` |
| :---: | :--- | :--- | :--- |
| **0** | `src/db_utils.py` *(config module — imported automatically by Steps 1–9)* | Central PostgreSQL SQLAlchemy engine, paths, SQL-block runner & optional OneDrive mirror. Quick verify: `python -c "import sys; sys.path.insert(0,'src'); import db_utils; print(db_utils.DATA_PKG_DIR)"` | *(Shared library — no direct files written)* |
| **1** | `python src/00_load_bronze.py` | Load all 37 raw CSVs into 4 `bronze_*` schemas via PostgreSQL `COPY` | `df_counts.pkl` |
| **2** | `python src/01_dq_audit.py` | Execute all 28 read-only SQL DQ audit & drill-down checks | `dq_audit_report.txt`, `dq_drilldown_report.txt` |
| **3** | `python src/02_build_silver.py` | Materialize 10 cleaned `silver.*` tables & post-build assertions | `df_verify_core.txt`, `df_verify_clinical.txt` |
| **4** | `python src/03_build_gold_bi.py` | Build `gold.bi_inpatient_case` & `gold.v_monthly_bi_kpis` | `bi_gold_summary.txt`, `gold_monthly_bi_kpis.csv` |
| **5** | `python src/03b_bi_charts.py` | Generate offline interactive HTML + 3 Matplotlib BI vector charts | `figures/bi_monthly_report.html`, `figures/bi_01..03.{svg,pdf}` |
| **6** | `python src/04a_hf_cohort_build.py` | Build `gold.fact_hf_research_cohort`, CKD-EPI 2021 eGFR & cohort checks | `hf_cohort_inspection.txt`, `hf_analysis_dataset.pkl` |
| **7** | `python src/04b_hf_analysis.py` | Run CONSORT, Table 1, clustered OLS/Logit, 7 sensitivity models & 4 figures | `hf_statistical_report.txt`, `figures/hf_01..04.{svg,pdf}` |
| **8** | `python src/05_fhir_export.py` | Export pseudonymized FHIR R4 NDJSON + Bundle + run HL7 Validator | `fhir/*.ndjson` (8 files), `fhir/sample_patient_bundle.json`, `fhir/fhir_validation_report.txt` *(+ gitignored `private/private_treuhandstelle_key.csv`)* |
| **9** | `streamlit run app/bi_monthly_report.py` | Launch interactive BI Standard-Monatsbericht (`http://localhost:8501`) | Live interactive dashboard (falls back to CSV if DB is offline) |

---

## Repository Structure

```text
case/
├── app/
│   └── bi_monthly_report.py          # Interactive Streamlit BI prototype (live DB + CSV fallback)
├── sql/
│   ├── 00_dq_audit.sql               # 28 read-only Bronze DQ & drill-down queries
│   ├── 01_silver_core.sql            # MPI person_id_map, dim_person, org hierarchy, stay/case bridge
│   ├── 02_silver_clinical.sql        # Normalized ICD-10-GM, OPS, cleaned vitals, harmonized LOINC labs
│   ├── 03_gold_monthly_bi.sql        # Additive BI monthly KPI semantic layer
│   └── 04_hf_cohort.sql              # Physical-stay HF cohort, comorbidities, 30d readmission flags
├── src/
│   ├── db_utils.py                   # Central SQLAlchemy engine, path config, SQL-block runner & OneDrive mirror
│   ├── 00_load_bronze.py             # Creates 4 Bronze schemas from DDL & bulk-loads all 37 raw CSVs
│   ├── 01_dq_audit.py                # Orchestrates all 28 SQL DQ checks & writes audit/drill-down reports
│   ├── 02_build_silver.py            # Materializes all 10 Core & Clinical Silver tables + integrity checks
│   ├── 03_build_gold_bi.py           # Builds Gold BI views, summary tables & portable CSV snapshot
│   ├── 03b_bi_charts.py              # Shared KPI rollup math, offline Plotly HTML report & 3 BI vector charts
│   ├── 04a_hf_cohort_build.py        # Builds HF cohort table, computes CKD-EPI 2021 eGFR & exports .pkl
│   ├── 04b_hf_analysis.py            # Runs Table 1, clustered OLS/Logit, 7 sensitivity specs & 4 HF figures
│   └── 05_fhir_export.py             # Exports pseudonymized FHIR R4 NDJSON + sample Bundle & runs HL7 CLI
├── outputs/
│   ├── *.txt, *.csv                  # Audit, BI summary & Heart Failure statistical reports
│   ├── figures/                      # Offline BI HTML + 7 vector figures (.svg & .pdf)
│   └── fhir/                         # 8 FHIR R4 NDJSON files + sample Bundle + HL7 validation report
├── .streamlit/config.toml            # Enforces crisp light theme in Streamlit
├── .env.example                      # Reference template for DB URL, data path & pseudonymization salt
├── .gitignore                        # Excludes .env, outputs/private/ (re-ID key), raw data & .pkl
├── environment.yaml                  # Exported Conda environment
├── requirements.txt                  # Minimal cross-platform Python dependencies
└── README.md
```

---

## Executive Highlights & Visual Showcase

### BI Standard-Monatsbericht (`n = 2,274` Coded/Billed Inpatient DRG Cases)

Hospital benchmark at **billing-case grain** (`entlassende Fachabteilung`), recovering **63** unlinked cases via fallback stay-case linkage and counting **11** *Fallzusammenführungen* once (`1` unlinked billed case lacks a stay/discharge month and is documented transparently):

| Hospital | Fallzahl | CMI | Mean LOS (d) | DRG mVWD (d) | VWD-Index | Erlös / Fall | Notfallquote | Abgerechnet |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Klinikum Nordstadt-Mitte** | 887 | 1.081 | 7.08 | 6.55 | 1.081 | €4,909 | 65.4% | 96.5% |
| **Klinik am Hafen** | 616 | 0.942 | 5.51 | 5.54 | **0.994** | €4,275 | 68.3% | 96.1% |
| **Kreisklinik Lindenau** | 424 | 0.914 | 6.85 | 6.33 | 1.082 | €4,142 | 53.8% | 96.5% |
| **Stadtkrankenhaus Birkenfeld** | 347 | **1.127** | 8.79 | 7.29 | **1.206** | **€5,114** | 68.9% | 96.5% |

*(Interactive drill-down with hospital/department/month filters is available in `app/bi_monthly_report.py` and as a 1-click offline HTML report in `outputs/figures/bi_monthly_report.html`.)*

#### BI Figure 1 — Hospital-Level Case Mix Index vs. Length of Stay Index
![BI Figure 1: Hospital Benchmark](outputs/figures/bi_01_hospital_benchmark.svg)

* **Takeaway:** **Stadtkrankenhaus Birkenfeld** posts both the highest complexity (**CMI 1.127**) and the longest relative stay (**VWD-Index 1.206**, +20.6% above DRG catalogue expectation), whereas **Klinik am Hafen** runs right on benchmark (**0.994**) with the shortest average stay (`5.51d`).

#### BI Figure 2 — Monthly Group Trends & Operational Completeness
![BI Figure 2: Monthly Trend](outputs/figures/bi_02_monthly_trend.svg)

* **Takeaway:** Group volume, CMI, and VWD-Index stay stable across the 21-month window except for two operational boundary artifacts flagged explicitly for management: **Jan 2025 go-live left-truncation** (`73` cases, low CMI `0.803`) and **Sep 2026 coding/billing lag** (`28.1%` billed as of the Oct 1 snapshot).

#### BI Figure 3 — Fair Specialty-Level Benchmarking Across Hospitals
![BI Figure 3: Department LOS Index](outputs/figures/bi_03_department_los_index.svg)

* **Takeaway:** Disaggregating by *Fachabteilung* reveals *why* Birkenfeld's headline VWD-Index is elevated—its portfolio is heavily weighted toward longer-stay **Geriatrie**, highlighting why executive hospital comparisons must stratify by specialty mix rather than comparing raw site averages alone.

---

### Heart Failure Register & Admission NT-proBNP Study (`n = 479` Stays, `427` Patients)

Harmonizing *MVZ Labor Hafen* lab records in the Silver layer rescued **102 Heart Failure stays (21.3%)** that would otherwise have been dropped due to missing LOINC codes, while preserving **4** assay-ceiling values (`>35,000 pg/mL`). Full CONSORT flow, Table 1, and all **7 sensitivity analyses** are stored in `outputs/hf_statistical_report.txt`.

#### HF Figure 1 — Length of Stay vs. Admission NT-proBNP (Outcome A, Unadjusted)
![HF Figure 1: Length of Stay by Admission NT-proBNP](outputs/figures/hf_01_los_by_ntprobnp.svg)

* **Takeaway:** Median hospital stay more than doubles across admission NT-proBNP quartiles—rising monotonically from **8.2d (Q1)** → **10.1d (Q2)** → **11.2d (Q3)** → **18.3d (Q4)** (Kruskal-Wallis $p < 0.001$; Spearman $\rho = 0.419$, $p < 0.001$). Assay-ceiling stays (`>35,000 pg/mL`, red triangles) and extreme stays (`>50d`) are retained transparently in the model fit.

#### HF Figure 2 — 30-Day All-Cause Readmission Risk & In-Hospital Decongestion Trajectory (Outcome B)
![HF Figure 2: 30-Day Readmission and Serial Trajectory](outputs/figures/hf_02_readmission_and_trajectory.svg)

* **Takeaway:** Among **433** readmission-eligible stays (excluding `15` in-hospital deaths and `31` Sept 2026 right-censored discharges; overall rate **9.7%**), 30-day readmission risk stays flat at **2.7% (Q1)** and **2.9% (Q2)** before surging more than fourfold above ~3,000 pg/mL to **12.7% (Q3)** and **20.4% (Q4)** ($\chi^2\ p < 0.001$). The right panel uncovers an important data-generation artifact: in-hospital `% change` collapses onto two discrete horizontal bands (**−35.0%** for 1 follow-up draw `×0.65`, **−57.8%** for 2 follow-up draws `×0.65²`), yielding no prognostic separation ($p = 0.543$).

#### HF Figure 3 — Multivariable Confounder-Adjusted Forest Plots (Outcomes A & B)
![HF Figure 3: Multivariable Forest Plot](outputs/figures/hf_03_multivariable_forest_plot.svg)

* **Takeaway:** After adjusting for age, sex, kidney function (CKD-EPI 2021 eGFR), NYHA Class IV, primary vs. secondary HF (`HD`/`ND`), admission urgency, and hospital fixed effects (with patient-clustered SEs), **admission NT-proBNP remains a strong independent predictor of both endpoints**: each 2× doubling increases LOS by **+16.5% [+12.3%, +20.8%]** ($p < 0.001$, Adj $R^2 = 0.46$) and raises 30-day readmission odds by **OR = 1.80 [1.16, 2.80]** ($p = 0.009$). Both effects hold across all 7 sensitivity specifications.

#### HF Figure 4 — 30-Day Readmission Discrimination (ROC Curves & Clinical Triage Cutoff)
![HF Figure 4: ROC Curve Comparison](outputs/figures/hf_04_roc_curves.svg)

* **Takeaway:** Admission NT-proBNP alone (**AUC = 0.747**) captures virtually all of the 5-predictor multivariable model's discrimination (**AUC = 0.756**), whereas serial `% change` performs at random chance (**AUC = 0.471**). Youden's $J$ identifies **`≥ 4,287 pg/mL`** (Sensitivity **79%**, Specificity **69%**) as a practical discharge-triage threshold for intensified post-discharge follow-up.

---
### Part Pseudonymized Native FHIR R4 Research Export (`60,524` Resources)

Exports the complete 479-stay Heart Failure cohort (`427` unique patients) as **FHIR Bulk Data NDJSON** (all **5 mandatory** + **3 optional** resource types) plus a 1-patient companion **`sample_patient_bundle.json`** (`63` linked resources covering all 8 types). Direct identifiers (`IDAT`: names, MRN, raw KVNR, PKV number, street/city, free text) are stripped; IDs are pseudonymized via **HMAC-SHA256** with patient-consistent **±30-day date-shifting** and coarsened birthdates/3-digit PLZ prefixes; the re-identification bridge is stored strictly outside the export folder (`outputs/private/`, gitignored).

| Validation Layer | Scope Checked | Result | Notes |
| :--- | :--- | :--- | :--- |
| **100% Python Structural & Reference Audit** | All `60,524` resources (8 NDJSON files) | **0** missing required fields, **0** broken refs | Covers `Organization` (16), `Patient` (427), `Coverage` (418), `Encounter` (479), `Condition` (1,669), `Observation` (37,616), `Procedure` (479), `MedicationAdministration` (19,420) |
| **100% Automated Zero-PII-Leakage Scan** | All 8 NDJSON files + `sample_patient_bundle.json` | **0** PII token hits | Verified against all patient names, KVNRs, MRNs & PKV numbers |
| **Official HL7 FHIR Validator CLI (`v7.0.10`)** | `sample_patient_bundle.json` (`4.0.1` + `de.basisprofil.r4#1.5.4`, Jurisdiction `DE`) | **`Success: 0 errors`** (`177` warnings, `44` notes) | Warnings are expected offline `-tx n/a` terminology/UCUM checks and omitted `dom-6` HTML narratives (see `outputs/fhir/fhir_validation_report.txt`) |

---


## AI-Tool Disclosure

AI assistants (Gemini) were used during development as an engineering collaborator for boilerplate SQL/Python scaffolding, Matplotlib/Plotly layout refinement, FHIR R4 profile lookup (`de.basisprofil.r4`, HL7 Vital Signs magic LOINC codes), and documentation drafting. All architectural choices (dual *"Fall"* grain, DQ Fix/Flag/Exclude rules, fallback stay-case bridge, laboratory unit harmonization, statistical modeling & sensitivity checks, synthetic trajectory forensics, and DSGVO/MII pseudonymization boundaries) were independently specified, verified empirically against PostgreSQL outputs, and reviewed line-by-line by the author.

---

## What I Would Do Next (With More Time)

1. **Automated Production DQ & CI/CD Pipeline:** Migrate SQL transformations into **dbt** with automated `dbt test` assertions (`not_null`, `unique`, freshness, lab-unit/LOINC drift alerts, and monthly billing-lag monitors) triggered on every ETL run.
2. **Deeper Clinical Research Extensions:** Add **Fine–Gray competing-risk survival modeling** for 30-day readmission (modeling the 15 in-hospital deaths explicitly rather than excluding them), evaluate **guideline-directed medical therapy (GDMT)** adherence from `medication_admin` (beta-blockers, ACEi/ARNi, MRA, loop diuretics), and apply **restricted cubic splines** for nonlinear NT-proBNP risk curves.
3. **Full MII Kerndatensatz (MII KDS) Profile & Terminology Server Validation:** Validate all exported FHIR resources directly against official **MII KDS** profiles (`MII_PR_Person_PatientPseudonymisiert`, `MII_PR_Labor_Laboruntersuchung`, `MII_PR_Diagnose_Condition`) connected to a live **Ontoserver** terminology service (resolving BfArM ICD-10-GM, OPS, ATC, and SNOMED CT dual-coding), and replace local HMAC scripts with a dedicated **gPAS / E-PIX Treuhandstelle** service.
4. **Expanded BI Controlling Metrics:** Add DRG **uGVD/oGVD** outlier share (*Abschläge* / *Zuschläge*), bed occupancy (*Bettenauslastung*), and multi-department transfer (*Verlegungs-*) attribution views alongside *entlassende Fachabteilung*.
