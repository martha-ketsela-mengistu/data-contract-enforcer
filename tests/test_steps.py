import os
import json
import warnings
warnings.filterwarnings("ignore")
from dotenv import load_dotenv
load_dotenv()

# Define the source
SOURCE = "outputs/migrate/data/week3/extractions.jsonl"

print("=== STEP 1: LOAD DATA ===")
import pandas as pd
records = []
with open(SOURCE, "r", encoding="utf-8") as f:
    for line in f:
        if not line.strip(): continue
        # flatten
        records.append(pd.json_normalize(json.loads(line)).iloc[0].to_dict())
df = pd.DataFrame(records)

# ---- COPY OF EXPLODE LOGIC FROM generator.py ----
list_columns = [col for col in df.columns if df[col].apply(lambda x: isinstance(x, list)).any()]
for arr_field in list_columns:
    df[arr_field] = df[arr_field].apply(lambda x: x if isinstance(x, list) else [])
    df = df.explode(arr_field).reset_index(drop=True)
    valid_dicts = df[arr_field].apply(lambda x: isinstance(x, dict))
    if valid_dicts.any():
        norm = pd.json_normalize(df[arr_field])
        norm.columns = [f"{arr_field}.{c}" for c in norm.columns]
        df = pd.concat([df.drop(columns=[arr_field]), norm], axis=1)

print(f"Success! After exploding arrays, dataset has {len(df)} rows.")
print(f"Columns discovered: {list(df.columns)}")


print("\n=== STEP 2: STRUCTURAL & STATISTICAL PROFILING ===")
print("Importing ydata_profiling (this might take a few seconds...)")
from ydata_profiling import ProfileReport

profile = ProfileReport(df, minimal=True, progress_bar=False)
desc = profile.get_description()
variables = getattr(desc, 'variables', desc.get('variables', {}) if hasattr(desc, 'get') else {})

print(f"Profile complete! Found {len(variables)} variables.")
print("Sample extracted metadata for 'confidence':")
conf_meta = variables.get("extracted_facts.0.confidence", variables.get("confidence", {}))
if conf_meta:
    print(f"  - Type: {conf_meta.get('type')}")
    print(f"  - Min: {conf_meta.get('min')}, Max: {conf_meta.get('max')}, Mean: {conf_meta.get('mean')}")
    print(f"  - Null fraction: {conf_meta.get('p_missing')}")
else:
    print("  - Confidence field not found identically structured.")


print("\n=== STEP 3: LINEAGE INJECTION ===")
lineage_path = "outputs/migrate/data/week4/lineage_snapshots.json"
downstream = []
if os.path.exists(lineage_path):
    with open(lineage_path, "r", encoding="utf-8") as f:
        lineage = json.load(f)
        edges = lineage.get("edges", []) + lineage.get("links", [])
        for e in edges:
            src = str(e.get("source", ""))
            if "week3" in src or "extractor" in src:
                downstream.append(e.get("target"))
    downstream = list(set(downstream))
    print(f"Found downstream consumers: {downstream}")
else:
    print(f"Lineage file not found at {lineage_path}")


print("\n=== STEP 4: LLM ANNOTATION CHECK ===")
import sys
api_key = os.environ.get("OPENROUTER_API_KEY")
if not api_key:
    print("OPENROUTER_API_KEY is not set. Skipping LLM API mock hit.")
else:
    print("OPENROUTER_API_KEY is set. The LLM annotator will be able to invoke Claude 3.5 Sonnet.")

print("\n=== TEST SCRIPT COMPLETE ===")
sys.exit(0)
