

# %%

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

# %%

