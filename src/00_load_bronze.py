

#%% Cell 1: Imports & configuration
import csv
from pathlib import Path
import pandas as pd

'''
    when running python src/00_load_bronze.py from the repo root on a fresh machine ,
    if importing db_utils without adding src/ to sys.path, 
    will raise ModuleNotFoundError: 
        No module named 'db_utils'.
'''
import sys
SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


# Pull central path & DB connection from db_utils.py
from db_utils import DATA_PKG_DIR, OUT_DIR, get_engine, mirror_to_onedrive


PKG_DIR = DATA_PKG_DIR                          # Points to F:\OneDrive\...\candidate_package
engine = get_engine()                           # Connects to localhost:5433/avelios_case


# Parent-before-child table order matching Avelios's 4 schema/*.sql files
MICROSERVICES = [
    {
        "schema": "bronze_registry",
        "ddl": PKG_DIR / "schema" / "01_registry_db.sql",
        "data_dir": PKG_DIR / "data" / "registry_db",
        "tables": [
            "org_unit", "org_unit_parent", "org_unit_external_id", "org_unit_category",
            "person_name", "address", "person", "person_identifier",
            "person_merge", "stay", "stay_unit_movement",
        ],
    },
    {
        "schema": "bronze_clinical",
        "ddl": PKG_DIR / "schema" / "02_clinical_db.sql",
        "data_dir": PKG_DIR / "data" / "clinical_db",
        "tables": [
            "condition_detail", "condition_entry", "condition_code",
            "surgery_class", "surgery_class_ops", "surgery",
            "drug_product", "medication_order", "medication_admin", "allergy",
        ],
    },
    {
        "schema": "bronze_observation",
        "ddl": PKG_DIR / "schema" / "03_observation_db.sql",
        "data_dir": PKG_DIR / "data" / "observation_db",
        "tables": [
            "obs_parameter", "obs_value", "analyte",
            "lab_report", "lab_panel", "lab_result",
        ],
    },
    {
        "schema": "bronze_finance",
        "ddl": PKG_DIR / "schema" / "04_finance_db.sql",
        "data_dir": PKG_DIR / "data" / "finance_db",
        "tables": [
            "insurer", "coverage", "finance_case", "finance_case_stay",
            "coverage_assignment", "coded_diagnosis", "coded_procedure",
            "drg_grouping", "icd_catalog", "ops_catalog",
        ],
    },
]

#%% Cell 2: Helper for PostgreSQL native COPY (works for psycopg2 & psycopg3)
def copy_csv_to_table(cur, schema: str, table: str, csv_path: Path) -> None:
    """Stream a UTF-8 CSV directly into PostgreSQL using explicit header columns."""
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        header_cols = next(csv.reader(f))
        cols_sql = ", ".join(f'"{c}"' for c in header_cols)

    copy_sql = (
        f'COPY "{schema}"."{table}" ({cols_sql}) '
        f"FROM STDIN WITH (FORMAT csv, HEADER true, DELIMITER ',', NULL '', ENCODING 'UTF8')"
    )

    with open(csv_path, "r", encoding="utf-8") as f:
        if hasattr(cur, "copy_expert"):          # psycopg2
            cur.copy_expert(copy_sql, f)
        else:                                    # psycopg (v3)
            with cur.copy(copy_sql) as copy:
                while chunk := f.read(65536):
                    copy.write(chunk)

#%% Cell 3: Recreate schemas, run original DDL files, and bulk-load all 37 CSVs
raw_conn = engine.raw_connection()
try:
    with raw_conn.cursor() as cur:
        # Prepare empty downstream schemas for Phases 2 & 3
        cur.execute("CREATE SCHEMA IF NOT EXISTS silver;")
        cur.execute("CREATE SCHEMA IF NOT EXISTS gold;")

        for svc in MICROSERVICES:
            schema = svc["schema"]
            print(f"\n--- Building schema: {schema} ---")

            # Wipe and recreate only this bronze schema for clean re-runs
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE;')
            cur.execute(f'CREATE SCHEMA "{schema}";')

            # Point PostgreSQL at this schema so the original .sql creates tables here
            cur.execute(f'SET search_path TO "{schema}";')
            cur.execute(svc["ddl"].read_text(encoding="utf-8"))

            # Bulk-load every CSV in parent-before-child order
            for table in svc["tables"]:
                csv_path = svc["data_dir"] / f"{table}.csv"
                copy_csv_to_table(cur, schema, table, csv_path)
                print(f"  Loaded {schema}.{table}")

        cur.execute("SET search_path TO public;")
    raw_conn.commit()
    print("\nAll 37 bronze tables loaded successfully.")
except Exception:
    raw_conn.rollback()
    raise
finally:
    raw_conn.close()

#%% Cell 4: Verify exact row counts across all 37 tables
# after initial running of the whole file, in the follow-up sessions, this cell can be run stand-alone.

rows = []
for svc in MICROSERVICES:
    schema = svc["schema"]
    for table in svc["tables"]:
        n = pd.read_sql(f'SELECT COUNT(*) AS n FROM "{schema}"."{table}"', engine).iloc[0, 0]
        rows.append({"schema": schema, "table": table, "row_count": int(n)})

df_counts = pd.DataFrame(rows)
print(df_counts.to_string(index=False))

# save to C:\project_folder + OneDrive.
OUT_DIR.mkdir(parents=True, exist_ok=True)
counts_pkl = OUT_DIR / "df_counts.pkl"
df_counts.to_pickle(counts_pkl)
mirror_to_onedrive(counts_pkl)


# %% output

'''
    --- Building schema: bronze_registry ---
      Loaded bronze_registry.org_unit
      Loaded bronze_registry.org_unit_parent
      Loaded bronze_registry.org_unit_external_id
      Loaded bronze_registry.org_unit_category
      Loaded bronze_registry.person_name
      Loaded bronze_registry.address
      Loaded bronze_registry.person
      Loaded bronze_registry.person_identifier
      Loaded bronze_registry.person_merge
      Loaded bronze_registry.stay
      Loaded bronze_registry.stay_unit_movement
    
    --- Building schema: bronze_clinical ---
      Loaded bronze_clinical.condition_detail
      Loaded bronze_clinical.condition_entry
      Loaded bronze_clinical.condition_code
      Loaded bronze_clinical.surgery_class
      Loaded bronze_clinical.surgery_class_ops
      Loaded bronze_clinical.surgery
      Loaded bronze_clinical.drug_product
      Loaded bronze_clinical.medication_order
      Loaded bronze_clinical.medication_admin
      Loaded bronze_clinical.allergy
    
    --- Building schema: bronze_observation ---
      Loaded bronze_observation.obs_parameter
      Loaded bronze_observation.obs_value
      Loaded bronze_observation.analyte
      Loaded bronze_observation.lab_report
      Loaded bronze_observation.lab_panel
      Loaded bronze_observation.lab_result
    
    --- Building schema: bronze_finance ---
      Loaded bronze_finance.insurer
      Loaded bronze_finance.coverage
      Loaded bronze_finance.finance_case
      Loaded bronze_finance.finance_case_stay
      Loaded bronze_finance.coverage_assignment
      Loaded bronze_finance.coded_diagnosis
      Loaded bronze_finance.coded_procedure
      Loaded bronze_finance.drg_grouping
      Loaded bronze_finance.icd_catalog
      Loaded bronze_finance.ops_catalog
    
    All 37 bronze tables loaded successfully.
                schema                table  row_count
       bronze_registry             org_unit         68
       bronze_registry      org_unit_parent         66
       bronze_registry org_unit_external_id         12
       bronze_registry    org_unit_category         20
       bronze_registry          person_name       2044
       bronze_registry              address       2044
       bronze_registry               person       2044
       bronze_registry    person_identifier       4038
       bronze_registry         person_merge         56
       bronze_registry                 stay       2990
       bronze_registry   stay_unit_movement       3026
       bronze_clinical     condition_detail       7170
       bronze_clinical      condition_entry       7170
       bronze_clinical       condition_code       9299
       bronze_clinical        surgery_class          9
       bronze_clinical    surgery_class_ops          6
       bronze_clinical              surgery       1003
       bronze_clinical         drug_product         27
       bronze_clinical     medication_order      10435
       bronze_clinical     medication_admin      48527
       bronze_clinical              allergy        249
    bronze_observation        obs_parameter         12
    bronze_observation            obs_value     105636
    bronze_observation              analyte         14
    bronze_observation           lab_report       5324
    bronze_observation            lab_panel      11278
    bronze_observation           lab_result      41512
        bronze_finance              insurer         14
        bronze_finance             coverage       2277
        bronze_finance         finance_case       2904
        bronze_finance    finance_case_stay       2825
        bronze_finance  coverage_assignment       2822
        bronze_finance      coded_diagnosis       6165
        bronze_finance      coded_procedure       2459
        bronze_finance         drg_grouping       2857
        bronze_finance          icd_catalog         78
        bronze_finance          ops_catalog         34

'''

# %%'

