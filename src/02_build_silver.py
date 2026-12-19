
"""
02_build_silver.py
------------------
PHASE 2: Orchestrates the Silver SQL integration layer (Case Part 1).
Executes each named '-- %%' block in sql/01_silver_core.sql (and next,
sql/02_silver_clinical.sql) sequentially via SQLAlchemy and verifies row counts.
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