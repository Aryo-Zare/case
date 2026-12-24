"""
    db_utils.py
    ---------------------------------------------------------------------------------
    Central helper module shared across all project scripts:
        - 00_load_bronze.py       (raw CSV ingestion into PostgreSQL)
        - 01_dq_audit.py          (automated data-quality audit reports)
        - 02_build_silver.py      (core & clinical Silver table materialization)
        - 03_build_gold_bi.py     (Gold monthly BI views & CSV snapshot)
        - 03b_bi_charts.py        (offline Plotly HTML + Matplotlib SVG/PDF figures)
        - 04a_hf_cohort_build.py  (Heart Failure research cohort & .pkl snapshot)
        - 04b_hf_analysis.py      (statistical modeling, sensitivity checks & figures)
        - 05_fhir_export.py       (pseudonymized FHIR R4 NDJSON + Bundle + HL7 CLI)
    --------------------------------------------------------------------------------
    Why this file exists (DRY principle — Don't Repeat Yourself):
        1. Single source of truth: Database connection details, folder paths, and
           SQL-block execution logic are defined once here and imported everywhere.
        2. Reproducibility on ANY computer: All scripts default to project-relative
           folders inside `<repo>/outputs/` with zero hardcoded drive letters, so
           a reviewer can clone the repository and run the entire pipeline out of
           the box.
        3. Optional local cloud backup: On your workstation, `mirror_to_onedrive()`
           automatically copies public outputs into your OneDrive backup folder —
           and silently skips mirroring on any machine where that folder does not
           exist.
    --------------------------------------------------------------------------------
    as a shared helper and configuration module, 
        every pipeline script (00 through 05) imports it automatically when executed.
        Hence, no need to execute it first-off !

    env_3
"""

import os                          # Reads optional environment variables (e.g. AVELIOS_DB_URL, AVELIOS_DATA_DIR)
import re                          # Built-in Regular Expressions module (splits .sql files into named cells)
import shutil                      # High-level file copying (copy2 preserves original timestamps & file metadata)
from pathlib import Path           # Object-oriented file paths (handles Windows '\' and Linux '/' safely)
import pandas as pd                # Returns SQL SELECT query results directly as Pandas DataFrames
from sqlalchemy import create_engine, text
# create_engine : creates a reusable connection factory ("engine") to PostgreSQL
# text          : wraps a raw SQL string so SQLAlchemy knows it is valid executable SQL


# =====================================================================
#---- 1. CENTRAL PATHS & DATABASE CONFIGURATION
# =====================================================================

# __file__   = full path to THIS file:      C:\code\case\src\db_utils.py
# .resolve() = converts to an absolute canonical path (resolves symlinks / '..')
# .parent    = one folder up:               C:\code\case\src
# .parent    = two folders up (repo root):  C:\code\case
# Every code and output folder (sql/, src/, app/, outputs/) is anchored here
# so the project works regardless of where the repo is cloned on disk.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# --- Project-relative output directories (always created inside the repo) ---
OUT_DIR = PROJECT_ROOT / "outputs"          # Text reports, CSV snapshots, intermediate .pkl files
FIG_DIR = OUT_DIR / "figures"               # All BI & HF visual artifacts (.html, .svg, .pdf)
FHIR_DIR = OUT_DIR / "fhir"                 # Pseudonymized FHIR R4 NDJSON, sample Bundle & HL7 log
PRIVATE_DIR = OUT_DIR / "private"           # Local Treuhandstelle key (NEVER mirrored, NEVER committed!)

# --- Location of Avelios's untouched original CSVs and schema/*.sql files ---
# Resolution priority (highest to lowest):
#   1) Environment variable `AVELIOS_DATA_DIR` (lets any reviewer point to their own download folder)
#   2) Repo-relative `<repo>/data/candidate_package` (standard convention if placed inside repo)
#   3) Your local OneDrive dataset directory (convenient fallback on your workstation)
_default_repo_data = PROJECT_ROOT / "data" / "candidate_package"
_default_local_data = Path(
    r"F:\OneDrive\Internet\computer\Datasets\SQL_datasets\AveliosCase_DS_BI_Research\candidate_package"
)
DATA_PKG_DIR = Path(
    os.getenv(
        "AVELIOS_DATA_DIR",
        str(_default_repo_data if _default_repo_data.exists() else _default_local_data),
    )
)

# --- Optional local OneDrive mirror for public artifacts ---
# os.getenv("ONEDRIVE_EXPORT_DIR", default) checks if an override was set in your OS or .env;
# otherwise it checks your standard OneDrive resources folder.
# The `.exists()` guard is the key to cross-machine portability:
#   - On YOUR PC (where F:\OneDrive\... exists): ONEDRIVE_MIRROR_DIR is a valid Path -> mirroring runs.
#   - On a REVIEWER'S PC (no F:\ drive)        : ONEDRIVE_MIRROR_DIR is None        -> mirroring is skipped cleanly.
_onedrive_candidate = Path(
    os.getenv(
        "ONEDRIVE_EXPORT_DIR",
        r"F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources",
    )
)
ONEDRIVE_MIRROR_DIR: Path | None = (
    _onedrive_candidate if _onedrive_candidate.exists() else None
)

# --- PostgreSQL connection string ---
# Conventional SQLAlchemy URL format:
#   dialect+driver://username:password@host:port/database_name
#   - postgresql+psycopg2 : use PostgreSQL via the psycopg2 Python DB-API driver
#   - postgres:BIG        : local superuser account and password
#   - localhost:5433      : local machine, PostgreSQL port (5433 on this PC; 5432 is default elsewhere)
#   - avelios_case        : target database created in pgAdmin
#
# Wrapping in `os.getenv("AVELIOS_DB_URL", ...)` allows reviewers to supply their own
# credentials/port via an environment variable without editing any Python source code,
# while preserving zero-config execution on your local machine.
DB_URL = os.getenv(
    "AVELIOS_DB_URL",
    "postgresql+psycopg2://postgres:BIG@localhost:5433/avelios_case",
)


def get_engine():
    """
    Create and return a SQLAlchemy Engine connected to PostgreSQL.

    Important nuance: create_engine() does NOT open a network connection immediately;
    it sets up a lazy connection pool and opens a physical socket only when the first
    query actually executes.
    """
    return create_engine(DB_URL)


# =====================================================================
#---- 2. OPTIONAL ONEDRIVE MIRRORING (WITH PRIVACY GUARDRAIL)
# =====================================================================

def mirror_to_onedrive(local_path: str | Path, subdir: str = "") -> Path | None:
    """
    Copy a generated artifact (single file OR all files inside a directory) from
    `<repo>/outputs/` to the optional local OneDrive backup folder.

    Why mirror AFTER writing to `<repo>/outputs/` instead of writing directly to OneDrive?
      - Every script remains 100% self-contained inside `<repo>/outputs/` on any machine.
      - Your workstation still receives automatic OneDrive cloud backups of figures,
        reports, and public FHIR files without cluttering code with hardcoded `F:\` paths.

    Parameters
    ----------
    local_path : str | Path
        Path to either:
          - one file (e.g., `OUT_DIR / "hf_statistical_report.txt"`), OR
          - a folder whose direct files should be copied (e.g., `FIG_DIR` or `FHIR_DIR`).
    subdir : str, optional
        Subfolder name inside `ONEDRIVE_MIRROR_DIR` (e.g., `"Figures"` or `"FHIR_resources"`).
        Pass `""` (default) to copy directly into the root of `ONEDRIVE_MIRROR_DIR`.

    Returns
    -------
    Path | None
        The destination file/folder path in OneDrive if mirroring ran,
        or `None` if `ONEDRIVE_MIRROR_DIR` does not exist on this computer.
    """
    # 1. Silent no-op on reviewer machines (or any PC without the OneDrive folder)
    if ONEDRIVE_MIRROR_DIR is None:
        return None

    # Resolve to an absolute canonical path so parent-directory comparisons cannot be fooled by '..'
    src = Path(local_path).resolve()
    private_root = PRIVATE_DIR.resolve()

    # 2. Hard governance guardrail (DSGVO / MII Treuhandstelle separation):
    #    `(src, *src.parents)` unpacks `src` itself plus every ancestor folder above it.
    #    If `outputs/private` appears anywhere in that chain, raise immediately so a
    #    re-identification key (`private_treuhandstelle_key.csv`) can NEVER sync to OneDrive.
    if private_root in (src, *src.parents):
        raise ValueError(f"Refusing to mirror private key material to OneDrive: {src}")

    # 3. Build target directory in OneDrive and create any missing parent folders safely
    #    - parents=True  : creates intermediate folders if needed
    #    - exist_ok=True : does not error if the folder already exists
    dest_dir = ONEDRIVE_MIRROR_DIR / subdir if subdir else ONEDRIVE_MIRROR_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)

    # 4. Copy either a single file or every top-level file inside a folder.
    #    Why `shutil.copy2()` instead of `shutil.copy()`?
    #    `copy2` preserves original modification timestamps and file metadata, which
    #    prevents OneDrive from seeing unnecessary timestamp diffs on unchanged files.
    if src.is_file():
        dest = dest_dir / src.name
        shutil.copy2(src, dest)
        return dest

    if src.is_dir():
        for item in src.iterdir():
            if item.is_file():
                shutil.copy2(item, dest_dir / item.name)
        return dest_dir

    # Path did not exist on disk (nothing to mirror)
    return None


# =====================================================================
#---- 3. READING & EXECUTING CELL-SEPARATED .sql FILES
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
    # so our regex matching behaves identically on Windows, macOS, and Linux.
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
      using bound SQL parameters instead of string concatenation (prevents SQL injection).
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
