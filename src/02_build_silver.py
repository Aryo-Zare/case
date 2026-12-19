
"""
    02_build_silver.py
    ------------------
    PHASE 2: Orchestrates the Silver SQL integration layer (Case Part 1).
    Executes each named '-- %%' block in sql/01_silver_core.sql (and next,
    sql/02_silver_clinical.sql) sequentially via SQLAlchemy and verifies row counts.
    
    
    cells : 2 , 3 : runs : C:\code\case\sql\01_silver_core.sql .   cell-186
    cells : 4 , 5 : runs : C:\code\case\sql\02_silver_clinical.sql  .  cell-188
    cell : 1 : common for both above.
    
"""
# cell-184

#%% Cell 1: Imports & DB engine
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from db_utils import PROJECT_ROOT, get_engine, run_sql_block

engine = get_engine()
SQL_CORE_PATH = PROJECT_ROOT / "sql" / "01_silver_core.sql"

#%% Cell 2: Build all 6 Core Silver tables in dependency order
# Order matters because downstream tables read upstream silver tables:
#   person_id_map -> dim_person -> fact_stay & fact_finance_case -> bridge_stay_finance_case
core_blocks = [
    "build_person_id_map",
    "build_dim_person",
    "build_dim_org_department",
    "build_fact_stay",
    "build_fact_finance_case",
    "build_bridge_stay_finance_case",
]

for block in core_blocks:
    print(f"Running {block} ...")
    run_sql_block(engine, SQL_CORE_PATH, block)

print("\nAll 6 core Silver tables built successfully.")

#%% Cell 3: Run built-in post-build verification assertions
df_verify_core = run_sql_block(engine, SQL_CORE_PATH, "verify_silver_core")
print("\n=== SILVER CORE VERIFICATION ===")
print(df_verify_core.to_string(index=False))

#---- save
df_verify_core.to_pickle(r'F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\df_verify_core.pkl')

# txt | notepad
file_path = r"F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\df_verify_core.txt"
with open(file_path, "w", encoding="utf-8") as f:
    f.write(df_verify_core.to_string(index=False))
# cell-186


#%% Cell 4: Build all 4 Clinical Silver tables (from sql/02_silver_clinical.sql)
# Each table reads from bronze_* AND upstream silver.* core tables (person_id_map,
# fact_stay, fact_finance_case, bridge_stay_finance_case), so Cells 1-2 must have
# already built the core tables in PostgreSQL.
SQL_CLINICAL_PATH = PROJECT_ROOT / "sql" / "02_silver_clinical.sql"

clinical_blocks = [
    "build_fact_diagnosis",
    "build_fact_procedure",
    "build_fact_vital",
    "build_fact_lab_result",
]

for block in clinical_blocks:
    print(f"Running {block} ...")
    run_sql_block(engine, SQL_CLINICAL_PATH, block)

print("\nAll 4 clinical Silver tables built successfully.")

#%% Cell 5: Verify Clinical Silver tables (row counts, DQ repairs & stay linkage)
df_verify_clinical = run_sql_block(engine, SQL_CLINICAL_PATH, "verify_silver_clinical")
print("\n=== SILVER CLINICAL VERIFICATION ===")
print(df_verify_clinical.to_string(index=False))

#---- save
df_verify_clinical.to_pickle(r'F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\df_verify_clinical.pkl')

# txt | notepad
file_path = r"F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\df_verify_clinical.txt"
with open(file_path, "w", encoding="utf-8") as f:
    f.write(df_verify_clinical.to_string(index=False))
# cell-188

# %%


