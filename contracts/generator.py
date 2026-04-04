import argparse
import json
import os
import io
import decimal
import shutil
import yaml
import logging
import pandas as pd

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
from datetime import datetime, timezone
from pathlib import Path
from ydata_profiling import ProfileReport
from typing import Dict, List, Any

# Ensure output directories exist first
os.makedirs("contracts", exist_ok=True)
os.makedirs("generated_contracts", exist_ok=True)

logging.basicConfig(
    filename='generator.log',
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None

def get_llm_annotation(col_name: str, table_name: str, sample_values: list, adjacent_cols: list) -> Dict[str, str]:
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not OpenAI or not api_key:
        return {
            "description": f"Auto-generated description for {col_name}",
            "validation_rule": "none",
            "relationship": "unknown"
        }
    
    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=api_key,
    )
    prompt = f"""
    Column: {col_name}
    Table: {table_name}
    Sample Values: {sample_values}
    Adjacent Columns: {adjacent_cols}
    
    Please provide:
    (a) a plain-English description of this column
    (b) a business rule as a validation expression
    (c) any cross-column relationship
    
    Output strictly as JSON with keys: 'description', 'validation_rule', 'relationship'.
    """
    
    try:
        response = client.chat.completions.create(
            model="google/gemini-2.5-pro",
            messages=[{"role": "user", "content": prompt}]
        )
        text = response.choices[0].message.content
        # Naive extraction of JSON chunk from markdown if present
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0]
        elif "```" in text:
            text = text.split("```")[1].split("```")[0]
        return json.loads(text.strip())
    except Exception as e:
        logger.warning(f"LLM annotation failed for {col_name}: {e}")
        return {
            "description": f"Auto-generated description for {col_name}",
            "validation_rule": "none",
            "relationship": "unknown"
        }

def load_jsonl_to_df(filepath: str) -> pd.DataFrame:
    records = []
    with open(filepath, 'r', encoding='utf-8') as f:
        for line in f:
            if not line.strip(): continue
            try:
                # Flatten the JSON record completely for profiling
                record = json.loads(line)
                flat_record = pd.json_normalize(record).iloc[0].to_dict()
                records.append(flat_record)
            except Exception as e:
                logger.error(f"Error parsing line: {e}")
    df = pd.DataFrame(records)
    # Dynamically find any columns that contain lists and explode them
    list_columns = [col for col in df.columns if df[col].apply(lambda x: isinstance(x, list)).any()]
    for arr_field in list_columns:
            # fill na with empty list to allow explode
            df[arr_field] = df[arr_field].apply(lambda x: x if isinstance(x, list) else [])
            df = df.explode(arr_field).reset_index(drop=True)
            # if the exploded elements are dicts, normalize them
            valid_dicts = df[arr_field].apply(lambda x: isinstance(x, dict))
            if valid_dicts.any():
                norm = pd.json_normalize(df[arr_field])
                norm.columns = [f"{arr_field}.{c}" for c in norm.columns]
                df = pd.concat([df.drop(columns=[arr_field]), norm], axis=1)
    return df

def map_pd_type_to_bitol(pd_type: str) -> str:
    pd_type = str(pd_type).lower()
    if 'int' in pd_type:
        return "integer"
    if 'float' in pd_type or 'numeric' in pd_type or 'real' in pd_type:
        return "number"
    if 'bool' in pd_type:
        return "boolean"
    if 'datetime' in pd_type:
        return "timestamp"
    if 'dict' in pd_type or 'object' in pd_type:
        return "object"
    if 'list' in pd_type:
        return "array"
    return "string"

def inject_lineage_context(contract: dict, contract_id: str,
                           lineage_path: str = None, registry_path: str = None) -> dict:
    """Enriches contract lineage using registry (primary) and lineage graph (enrichment)."""
    downstream_from_lineage = []
    if lineage_path and os.path.exists(lineage_path):
        try:
            with open(lineage_path, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            # Support both single JSON object and JSONL
            if content.startswith('[') or content.startswith('{'):
                try:
                    snapshot = json.loads(content)
                    if isinstance(snapshot, list):
                        snapshot = snapshot[-1]
                except json.JSONDecodeError:
                    lines = [l for l in content.splitlines() if l.strip()]
                    snapshot = json.loads(lines[-1])
            else:
                lines = [l for l in content.splitlines() if l.strip()]
                snapshot = json.loads(lines[-1])

            prefix = contract_id.split('-')[0]
            producer_nodes = [
                n.get('node_id', n.get('id', ''))
                for n in snapshot.get('nodes', [])
                if prefix in n.get('node_id', n.get('id', ''))
            ]
            for edge in snapshot.get('edges', []) + snapshot.get('links', []):
                src = edge.get('source', '')
                rel = edge.get('relationship', edge.get('type', ''))
                if src in producer_nodes and rel in ('PRODUCES', 'WRITES', 'CONSUMES'):
                    downstream_from_lineage.append({
                        'node_id': edge.get('target', 'unknown'),
                        'relationship': rel
                    })
        except Exception as e:
            logger.warning(f"Could not parse lineage graph: {e}")

    registry_subscribers = []
    if registry_path and os.path.exists(registry_path):
        try:
            with open(registry_path, 'r', encoding='utf-8') as f:
                registry = yaml.safe_load(f)
            registry_subscribers = [
                s['subscriber_id']
                for s in registry.get('subscriptions', [])
                if s.get('contract_id') == contract_id
            ]
        except Exception as e:
            logger.warning(f"Could not parse registry: {e}")

    contract['lineage'] = {
        'upstream': [],
        'downstream_nodes_from_lineage': downstream_from_lineage,
        'registry_subscribers': registry_subscribers,
        'note': ('Blast radius uses registry_subscribers as primary source. '
                 'downstream_nodes_from_lineage is enrichment only.')
    }
    return contract


def write_snapshot(contract_path: str, contract_id: str):
    """Write a timestamped schema snapshot for SchemaEvolutionAnalyzer."""
    snap_dir = Path('schema_snapshots') / contract_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    dest = snap_dir / f'{ts}.yaml'
    shutil.copy(contract_path, dest)
    logger.info(f"Snapshot written: {dest}")
    return str(dest)

def generate_contract(source_path: str, output_dir: str,
                      contract_id: str = None,
                      lineage_path: str = None,
                      registry_path: str = None):
    if not os.path.exists(output_dir):
        os.makedirs(output_dir, exist_ok=True)

    basename = os.path.basename(source_path).replace('.jsonl', '').replace('.json', '')
    parent_dir = os.path.basename(os.path.dirname(source_path))

    if not contract_id:
        contract_id = f"{parent_dir}-{basename}"
    contract_name = contract_id.replace('-', '_')
    
    logger.info(f"Loading data from {source_path}...")
    df = load_jsonl_to_df(source_path)
    
    logger.info("Running profile report...")
    profile = ProfileReport(df, minimal=True, progress_bar=False)
    desc = profile.get_description()
    
    variables = getattr(desc, 'variables', desc.get('variables', {}) if hasattr(desc, 'get') else {})
    
    schema_definition = {}
    dbt_columns = []
    soda_checks = [
        f"- row_count >= {len(df) if len(df) > 0 else 1}"
    ]
    
    all_columns = list(df.columns)
    
    for col_name, var_info in variables.items():
        vtype = var_info.get('type', 'Unsupported')
        bitol_type = map_pd_type_to_bitol(vtype)
        null_frac = var_info.get('p_missing', 0.0)
        is_required = bool(null_frac == 0.0)
        
        # sample values, safely handling unhashable lists/dicts
        samples = df[col_name].dropna().astype(str).unique()[:5].tolist()
        
        # Structural 
        schema_definition[col_name] = {
            "type": bitol_type,
            "required": is_required
        }
        
        dbt_col = {"name": col_name, "tests": []}
        if is_required:
            dbt_col["tests"].append("not_null")
            soda_checks.append(f"- missing_count({col_name}) = 0")
        
        # Determine uniqueness
        distinct_count = var_info.get('n_distinct', 0)
        total_count = var_info.get('n', 1)
        if distinct_count == total_count and total_count > 1:
            schema_definition[col_name]["unique"] = True
            dbt_col["tests"].append("unique")
            soda_checks.append(f"- duplicate_count({col_name}) = 0")
            
        # Enums based on cardinality (if <= 5 distinct values and it's a string)
        if bitol_type == "string" and 0 < distinct_count <= 5 and null_frac < 1.0:
            # handle unhashable elements properly before sending to dbt accepted_values
            try:
                enum_vals = df[col_name].dropna().unique().tolist()
                schema_definition[col_name]["enum"] = enum_vals
                dbt_col["tests"].append({"accepted_values": {"values": enum_vals}})
            except TypeError:
                pass # skip enums if the column contains unhashable types like lists
            
        # Statistical for Numeric
        if bitol_type in ["integer", "number"]:
            stats = ["min", "max", "mean", "std"]
            for s in stats:
                val = var_info.get(s)
                if val is not None and not pd.isna(val):
                    # add bounds
                    if s == "min": 
                        schema_definition[col_name]["minimum"] = float(val)
                    if s == "max": 
                        schema_definition[col_name]["maximum"] = float(val)
                        
            # Confidence specific rule
            if 'confidence' in col_name.lower():
                schema_definition[col_name]["minimum"] = 0.0
                schema_definition[col_name]["maximum"] = 1.0
                schema_definition[col_name]["description"] = "Must be a probability fraction (0.0 to 1.0)"
                mean_val = var_info.get('mean', 0.5)
                if pd.notna(mean_val):
                    if mean_val > 0.99:
                        logger.warning(f"Confidence mean > 0.99 for {col_name}. Almost certainly clamped.")
                    elif mean_val < 0.01:
                        logger.warning(f"Confidence mean < 0.01 for {col_name}. Almost certainly broken.")
                
                soda_checks.append(f"- min({col_name}) >= 0.0")
                soda_checks.append(f"- max({col_name}) <= 1.0")

        # Fallback annotation to avoid lots of LLM hits, usually only invoke on vague column names
        # In a real pipeline, we might do it for all if we have enough API credits.
        if len(col_name) < 5 or col_name.startswith("id_"):
            ann = get_llm_annotation(col_name, contract_id, samples, all_columns)
            schema_definition[col_name]["description"] = ann.get("description", "Unknown")
            schema_definition[col_name]["x-business-rule"] = ann.get("validation_rule", "none")
            
        if "description" not in schema_definition[col_name]:
            schema_definition[col_name]["description"] = f"Auto-inferred field {col_name}"
            
        dbt_columns.append(dbt_col)
        
    contract = {
        "kind": "DataContract",
        "apiVersion": "v3.0.0",
        "id": contract_id,
        "info": {
            "title": f"Auto-generated contract for {contract_id}",
            "version": "1.0.0",
            "owner": "generated-by-enforcer"
        },
        "servers": {
            "local": {
                "type": "local",
                "path": source_path,
                "format": "jsonl"
            }
        },
        "schema": schema_definition,
        "quality": {
            "type": "SodaChecks",
            "specification": {
                f"checks for {contract_id}": soda_checks
            }
        },
        "lineage": {}
    }

    # Inject lineage context from registry (primary) + lineage graph (enrichment)
    contract = inject_lineage_context(contract, contract_id, lineage_path, registry_path)

    date_suffix = datetime.now(timezone.utc).strftime('%Y%m%d')

    # 1. Output Bitol YAML
    bitol_path = os.path.join(output_dir, f"{contract_name}_{date_suffix}.yaml")
    with open(bitol_path, 'w') as f:
        yaml.dump(contract, f, sort_keys=False, default_flow_style=False)

    # 2. Write timestamped schema snapshot for SchemaEvolutionAnalyzer
    write_snapshot(bitol_path, contract_id)

    # 3. Output dbt YAML
    dbt_schema = {
        "version": 2,
        "models": [
            {
                "name": contract_id,
                "description": f"Auto-generated dbt model for {contract_id}",
                "columns": dbt_columns
            }
        ]
    }
    dbt_path = os.path.join(output_dir, f"{contract_name}_{date_suffix}_dbt.yml")
    with open(dbt_path, 'w') as f:
        yaml.dump(dbt_schema, f, sort_keys=False, default_flow_style=False)

    logger.info(f"Generated Bitol contract at {bitol_path}")
    logger.info(f"Generated dbt schema at {dbt_path}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate Baseline Data Contracts")
    parser.add_argument("--source", type=str, required=True, help="Input JSONL file")
    parser.add_argument("--output", type=str, required=True, help="Output directory for contracts")
    parser.add_argument("--contract-id", type=str, default=None,
                        help="Override auto-generated contract ID")
    parser.add_argument("--lineage", type=str, default=None,
                        help="Path to lineage_snapshots.json for lineage enrichment")
    parser.add_argument("--registry", type=str, default=None,
                        help="Path to subscriptions.yaml for registry-first blast radius")
    args = parser.parse_args()

    generate_contract(
        args.source,
        args.output,
        contract_id=args.contract_id,
        lineage_path=args.lineage,
        registry_path=args.registry,
    )
