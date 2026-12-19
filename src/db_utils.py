

"""
    db_utils.py
    -----------
    Central helper module shared across all project scripts 
        (00_load_bronze, 01_dq_audit, 03_bi_charts, 04_hf_research, 05_fhir_export).
    
    Why this file exists (DRY principle — Don't Repeat Yourself):
    Instead of copy-pasting the database URL and SQL-file-loading code into
    every Python script, we define them once here and import them everywhere.
"""

import re                          # Built-in Python module for Regular Expressions (pattern-based text splitting)
from pathlib import Path           # Object-oriented file paths (safer than raw strings on Windows/Linux)
import pandas as pd                # Used to return SQL query results directly as a DataFrame
from sqlalchemy import create_engine, text
# create_engine : creates a reusable connection factory ("engine") to PostgreSQL
# text          : wraps a raw SQL string so SQLAlchemy knows it is valid executable SQL


# =====================================================================
#---- 1. CENTRAL PATHS & DATABASE CONFIGURATION
# =====================================================================

# __file__  = full path to THIS file:      C:\code\case\src\db_utils.py
# .resolve()= converts to an absolute canonical path
# .parent   = one folder up:               C:\code\case\src
# .parent   = two folders up (repo root):  C:\code\case
# All code folders (sql/, src/, outputs/) are referenced relative to PROJECT_ROOT.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Location of Avelios's untouched original CSVs and schema/*.sql files
DATA_PKG_DIR = Path(
    r"F:\OneDrive\Internet\computer\Datasets\SQL_datasets\AveliosCase_DS_BI_Research\candidate_package"
)

# Central OneDrive folder for ALL exported visual artifacts (.svg, .pdf, .html)
# across Phases 3 and 4. Keeping generated figures in OneDrive provides automatic
# cloud backup while keeping the C:\code\case Git repository clean and lightweight.
FIG_DIR = Path(
    r"F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures"
)


# Direct PostgreSQL connection string (conventional format):
#   dialect+driver://username:password@host:port/database_name
#   - postgresql+psycopg2 : use PostgreSQL with the psycopg2 Python driver
#   - postgres:BIG        : local superuser account and password
#   - localhost:5433      : local machine, PostgreSQL 19 port
#   - avelios_case        : target database created in pgAdmin
# hardcoding works fine for a local synthetic test DB;
# in production or public repos, credentials would be loaded from environment variables.
DB_URL = "postgresql+psycopg2://postgres:BIG@localhost:5433/avelios_case"


def get_engine():
    """
    Create and return a SQLAlchemy Engine connected to our local PostgreSQL database.

    Important nuance: create_engine() does NOT open a network connection immediately;
    it sets up a connection pool and opens a connection only when a query actually runs.
    """
    return create_engine(DB_URL)


# =====================================================================
#---- 2. READING & EXECUTING CELL-SEPARATED .sql FILES
# =====================================================================

def parse_sql_blocks(sql_path: str | Path) -> dict[str, str]:
    """
    Read a .sql file containing named blocks separated by '-- %% block_name'
    and return a dictionary: { "block_name": "SELECT ...;" }.

    Example inside a .sql file:
        -- %% first_check
        SELECT COUNT(*) FROM bronze_registry.stay;

        -- %% second_check
        SELECT COUNT(*) FROM bronze_finance.finance_case;
    """
    # Read the entire .sql file as UTF-8 text.
    # .replace("\r\n", "\n") normalizes Windows line endings (CRLF) to Unix (LF)
    # so our regex matching behaves identically on Windows and Linux/Mac.
    content = Path(sql_path).read_text(encoding="utf-8").replace("\r\n", "\n")

    # Split the text whenever a line matches "-- %% <block_name>":
    #   (?m)  = multiline mode (^ and $ match start/end of EACH line, not just the whole file)
    #   ^     = start of a line
    #   --    = SQL comment prefix
    #   \s*   = zero or more spaces
    #   %%    = our cell delimiter (mirrors Spyder's #%% convention)
    #   (\S+) = CAPTURE GROUP: one or more non-whitespace characters -> the block_name
    #   $     = end of the line
    #
    # Because (\S+) is in parentheses, re.split() KEEPS the captured block names in the list:
    #   parts[0] = top-of-file header comments before the first '-- %%' (ignored)
    #   parts[1] = first block_name,   parts[2] = first SQL body
    #   parts[3] = second block_name,  parts[4] = second SQL body, ...
    parts = re.split(r"(?m)^--\s*%%\s*(\S+)\s*$", content)

    # Walk through pairs (index 1 & 2, index 3 & 4, ...) using step=2
    # and strip leading/trailing blank lines from each SQL query.
    blocks = {
        parts[i]: parts[i + 1].strip()
        for i in range(1, len(parts), 2)
    }
    return blocks


def run_sql_block(
    engine,
    sql_path: str | Path,
    block_name: str,
    params: dict | None = None,
) -> pd.DataFrame | None:
    """
    Execute ONE named SQL block from a .sql file against PostgreSQL.

    - If the SQL block is a SELECT query (returns rows), returns a Pandas DataFrame.
    - If the SQL block is a CREATE TABLE / DROP / INSERT statement (no rows), returns None.
    - Optional 'params' lets you safely pass variables (e.g., {"cutoff": "2026-10-01"})
      without string concatenation (prevents SQL injection).
    """
    # 1. Load all named blocks from the .sql file
    blocks = parse_sql_blocks(sql_path)

    # 2. Fail fast with a clear message if there is a typo in block_name
    if block_name not in blocks:
        raise KeyError(f"SQL block '{block_name}' not found in {sql_path}")

    sql_query = blocks[block_name]

    # 3. Open a managed database transaction using 'with engine.begin() as conn:'
    #    - Automatically COMMITS changes (like CREATE TABLE) if the block succeeds.
    #    - Automatically ROLLS BACK if an error happens, leaving the DB clean.
    #    - Automatically returns the connection to the pool when done.
    with engine.begin() as conn:
        # text() marks sql_query as raw SQL; params or {} safely passes any parameters
        result = conn.execute(text(sql_query), params or {})

        # SELECT queries have result.returns_rows == True;
        # DDL/DML commands (CREATE TABLE, DROP TABLE) have returns_rows == False.
        if result.returns_rows:
            # Fetch all rows and pair them with the exact PostgreSQL column names
            return pd.DataFrame(result.fetchall(), columns=list(result.keys()))

    return None

# %%'

# Reloaded modules: db_utils
