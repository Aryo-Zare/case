


# %% preparations to export to FHIR 
# %%% get exact column names in the sql database.

import pandas as pd
from db_utils import get_engine

engine = get_engine()
q = """
SELECT table_schema, table_name, string_agg(column_name, ', ' ORDER BY ordinal_position) AS columns
FROM information_schema.columns
WHERE table_schema IN ('silver', 'bronze_registry', 'bronze_clinical', 'bronze_finance')
  AND (
      table_schema = 'silver'
      OR table_name ~* '(org|hosp|clinic|proc|ops|cov|insur|payer|med)'
  )
GROUP BY 1, 2
ORDER BY 1, 2;
"""
df_cols = pd.read_sql(q, engine)
for _, r in df_cols.iterrows():
    print(f"{r['table_schema']}.{r['table_name']}:\n  {r['columns']}\n")


df_cols.to_excel(r'F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\table_columns.xlsx')

# %%%% out


df_cols.shape
    # Out[6]: (22, 3)

df_cols.columns
    # Out[8]: Index(['table_schema', 'table_name', 'columns'], dtype='str')

df_cols.index
    # Out[9]: RangeIndex(start=0, stop=22, step=1)

# %%% Drug Catalog Tables 

import pandas as pd
from db_utils import get_engine

engine = get_engine()

# 1. Inspect drug catalog table(s) in bronze_clinical (for drug_product_id lookup)
q_drug = """
SELECT table_name, string_agg(column_name, ', ' ORDER BY ordinal_position) AS columns
FROM information_schema.columns
WHERE table_schema = 'bronze_clinical'
  AND table_name ~* '(drug|pharm|atc|subst|prod)'
GROUP BY 1 ORDER BY 1;
"""
df_drug_tables = pd.read_sql(q_drug, engine)
print("=== Drug Catalog Tables ===")
print(df_drug_tables.to_string(index=False))

# Peek at first 5 rows of each matched drug table
for tbl in df_drug_tables["table_name"]:
    print(f"\n--- Sample rows: bronze_clinical.{tbl} ---")
    print(pd.read_sql(f"SELECT * FROM bronze_clinical.{tbl} LIMIT 5;", engine).to_string(index=False))

# 2. Check distinct coded values needed for FHIR value-set mapping
for label, sql in [
    ("medication_admin.status",       "SELECT status, COUNT(*) FROM bronze_clinical.medication_admin GROUP BY 1 ORDER BY 2 DESC;"),
    ("medication_order.intake_route", "SELECT intake_route, COUNT(*) FROM bronze_clinical.medication_order GROUP BY 1 ORDER BY 2 DESC;"),
    ("fact_finance_case.coverage_type","SELECT coverage_type, COUNT(*) FROM silver.fact_finance_case GROUP BY 1 ORDER BY 2 DESC;"),
    ("fact_vital.ucum_code / unit",   "SELECT parameter_name, valid_loinc_code, unit_text, ucum_code, COUNT(*) FROM silver.fact_vital GROUP BY 1,2,3,4 ORDER BY 1;"),
]:
    print(f"\n=== {label} ===")
    print(pd.read_sql(sql, engine).to_string(index=False))

# %%%% out

'''
    === Drug Catalog Tables ===
      table_name                 columns
    drug_product id, name, atc_code, pzn
    
    --- Sample rows: bronze_clinical.drug_product ---
      id                           name atc_code      pzn
    1001      Furosemid 40 mg Tabletten  C03CA01 04212346
    1002  Bisoprolol 5 mg Filmtabletten  C07AB07 01234578
    1003        Ramipril 5 mg Tabletten  C09AA05 07654321
    1004  Spironolacton 25 mg Tabletten  C03DA01 03456782
    1005 Enoxaparin 40 mg Fertigspritze  B01AB05 02345674
    
    === medication_admin.status ===
     status  count
          4  44460
          3   1462
          5   1415
          7   1006
          6    184
    
    === medication_order.intake_route ===
    intake_route  count
            oral   6911
            i.v.   1803
            s.c.   1561
       inhalativ    160
    
    === fact_finance_case.coverage_type ===
     coverage_type  count
               1.0   2444
               2.0    304
               NaN     82
               4.0     41
               3.0     33
    
    === fact_vital.ucum_code / unit ===
         parameter_name valid_loinc_code unit_text ucum_code  count
           Atemfrequenz           9279-1      /min      /min   7928
              Blutdruck          85354-9       NaN       NaN  14440
            Diastolisch           8462-4      mmHg    mm[Hg]  14440
     Glasgow Coma Scale              NaN       NaN       NaN    192
          Körpergewicht          29463-7        kg        kg   3267
            Körpergröße           8302-2        cm        cm   1373
                   Puls           8867-4      /min      /min  14440
         Sauerstoffgabe              NaN       NaN       NaN   2125
    Sauerstoffsättigung          59408-5         %         %  14440
          Schmerz (NRS)              NaN       NaN       NaN   3728
             Systolisch           8480-6      mmHg    mm[Hg]  14440
         Temperatur           8310-5        °C       Cel  14440
'''

# %% explore

df = pd.read_sql("SELECT * FROM bronze_observation.analyte", engine)

df.shape
    # Out[8]: (14, 4)

df
    # Out[9]: 
    #                                       id  ... loinc_code
    # 0   7451028a-4edb-49e8-8b79-0c3cfe34b5ba  ...     2160-0
    # 1   bfd4a0bd-4baf-430f-842b-0c21bcdca66f  ...     2951-2
    # 2   9d162acc-0b0f-4166-9922-114d53b44705  ...     2823-3
    # 3   c3c66edc-3e81-4ee3-a41d-fdf42521a652  ...     1988-5
    # 4   5d1fe77c-f78c-466a-91c5-db00e78a1e4f  ...     2345-7
    # 5   79e11070-00dc-4fcb-8601-ce55997636ad  ...      718-7
    # 6   04f975ee-a6eb-46d6-9789-7fe1814f06dc  ...     6690-2
    # 7   354d01cc-043b-48e4-ac8b-cb2745c46690  ...      777-3
    # 8   1cf2e630-ce99-4599-97b5-3e986d960c96  ...    33762-6
    # 9   32ae8227-cfd9-4558-8df6-21382438cd32  ...    67151-1
    # 10  155b2f17-dc25-48f5-afde-1b30ea3eda6b  ...     4548-4
    # 11  871fde25-c8e8-4456-a119-585c23c0ae00  ...        NaN
    # 12  d11e53c8-38e2-4578-a454-a3dadb7db297  ...        NaN
    # 13  b773402b-93f2-4c9c-9227-fa67aae06d66  ...        NaN
    
    # [14 rows x 4 columns]

# %% ndjson 

import json
from itertools import islice
from pathlib import Path

FHIR_DIR = Path(r"C:\code\case\outputs\fhir")

def peek_ndjson(filename: str, n: int = 2) -> list[dict]:
    """Stream and pretty-print the first n FHIR resources from an .ndjson file."""
    path = FHIR_DIR / filename
    records = []
    with path.open("r", encoding="utf-8") as fh:
        for i, line in enumerate(islice(fh, n), start=1):
            obj = json.loads(line)
            records.append(obj)
            print(f"\n--- {filename} | Line {i} ({obj['resourceType']}/{obj['id']}) ---")
            print(json.dumps(obj, indent=2, ensure_ascii=False))
    return records

# %%% inspect


# 1. Inspect the first 2 Patients and first Encounter
pats = peek_ndjson("Patient.ndjson", n=2)
encs = peek_ndjson("Encounter.ndjson", n=1)

# 2. Stream Observation.ndjson until you find a specific record (e.g., censored >35,000 NT-proBNP)
with (FHIR_DIR / "Observation.ndjson").open("r", encoding="utf-8") as fh:
    for line in fh:
        obj = json.loads(line)
        if obj.get("valueQuantity", {}).get("comparator") == ">":
            print("\n--- Censored >35,000 NT-proBNP Observation ---")
            print(json.dumps(obj, indent=2, ensure_ascii=False))
            break


# output saved to :
    # F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\FHIR_resources  |  test__.json

# %%'

# test for GitHub linsuistics.