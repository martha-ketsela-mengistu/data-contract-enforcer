import argparse
import sys
import yaml
import json
import os
import duckdb
import pandas as pd
import logging
import hashlib
import uuid
from datetime import datetime
try:
    from soda.scan import Scan
    SODA_AVAILABLE = True
except ImportError:
    SODA_AVAILABLE = False
from typing import Dict, Any, List

# Setup logging
logging.basicConfig(
    filename='runner.log',
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

def load_jsonl_to_duckdb(jsonl_path: str, table_name: str, conn: duckdb.DuckDBPyConnection):
    """
    Loads a JSONL file into a DuckDB table.
    Handles nested arrays by flattening them if they exist.
    """
    logger.info(f"Loading {jsonl_path} into DuckDB table {table_name}")
    try:
        # We use pandas for flattening as it's more stable for nested structures than this environment's DuckDB
        logger.info(f"Flattening with Pandas...")
        df = pd.read_json(jsonl_path, lines=True)
        
        # Explosion logic (matching generator.py)
        list_cols = [col for col in df.columns if any(isinstance(val, list) for val in df[col].dropna())]
        if list_cols:
            # Explode the first list column found to maintain row alignment
            # In multi-list scenarios, this matches the generator's sampling behavior
            df = df.explode(list_cols[0])
            
        # Normalization logic for nested dicts/structs
        # Use json_normalize then prefix-join to mirror the generator's dot notation
        flat_df = pd.json_normalize(df.to_dict(orient='records'), sep='.')
        
        # Register the flattened dataframe in DuckDB
        conn.register(table_name, flat_df)
        # Create a persistent table from the registered view to avoid scope issues
        conn.execute(f"CREATE TABLE {table_name}_final AS SELECT * FROM {table_name}")
        conn.execute(f"DROP VIEW {table_name}")
        conn.execute(f"ALTER TABLE {table_name}_final RENAME TO {table_name}")

        logger.info(f"Successfully loaded and flattened {jsonl_path} into DuckDB table {table_name}")
        logger.info(f"Columns: {list(flat_df.columns)}")
    except Exception as e:
        logger.error(f"Failed to load/flatten JSONL: {e}")
        raise
    except Exception as e:
        logger.error(f"Failed to load JSONL to DuckDB: {e}")
        raise

def translate_contract_to_soda(contract: Dict[str, Any], dataset_name: str) -> str:
    """
    Translates Bitol Contract schema and quality sections into Soda Checks YAML.
    """
    checks = {
        f"checks for {dataset_name}": []
    }
    
    # 1. Row Count Check (from quality section if exists, or default)
    quality = contract.get("quality", {})
    spec = quality.get("specification", {})
    for key, value in spec.items():
        if isinstance(value, list):
            for v in value:
                # Bitol stores them as strings with dashes often, clean up for Soda
                clean_v = v.lstrip("- ").strip()
                checks[f"checks for {dataset_name}"].append(clean_v)

    # 2. Schema Validation (from schema section)
    schema = contract.get("schema", {})
    for col, props in schema.items():
        # Check required
        if props.get("required"):
            checks[f"checks for {dataset_name}"].append(f"missing_count({col}) = 0")
        
        # Check uniqueness
        if props.get("unique"):
            checks[f"checks for {dataset_name}"].append(f"duplicate_count({col}) = 0")
            
        # Check enum
        if "enum" in props:
            vals = [str(v) for v in props["enum"]]
            valid_list = ", ".join([f"'{v}'" for v in vals])
            checks[f"checks for {dataset_name}"].append(f"invalid_count({col}) = 0:\n    valid values: [{valid_list}]")

        # Range checks for numbers
        if props.get("type") in ["number", "integer"]:
            if "minimum" in props:
                checks[f"checks for {dataset_name}"].append(f"min({col}) >= {props['minimum']}")
            if "maximum" in props:
                checks[f"checks for {dataset_name}"].append(f"max({col}) <= {props['maximum']}")

    return yaml.dump(checks)

def run_soda_scan(conn: duckdb.DuckDBPyConnection, dataset_id: str, soda_checks_yaml: str):
    """Executes a Soda scan using the provided connection and checks."""
    scan = Scan()
    scan.set_data_source_name("duckdb")
    scan.add_duckdb_connection(conn, "duckdb")
    scan.add_sodacl_yaml_str(soda_checks_yaml)
    scan.execute()
    
    results = {
        "status": "passed" if scan.has_error_or_failure() == False else "failed",
        "metrics": {"total_checks": len(scan._checks), "passed": 0, "failed": 0, "error": 0},
        "failures": []
    }
    for check in scan._checks:
        if check.outcome == 'pass': results["metrics"]["passed"] += 1
        elif check.outcome == 'fail':
            results["metrics"]["failed"] += 1
            results["failures"].append({"check": str(check), "outcome": "fail"})
        else:
            results["metrics"]["error"] += 1
            results["failures"].append({"check": str(check), "outcome": "error"})
    return results

def run_duckdb_validation(conn: duckdb.DuckDBPyConnection, dataset_id: str, contract: Dict[str, Any]):
    """Fallback validation logic using pure DuckDB SQL."""
    logger.info(f"Running DuckDB-native validation for {dataset_id}")
    results = {
        "status": "passed",
        "metrics": {"total_checks": 0, "passed": 0, "failed": 0, "warned": 0, "error": 0},
        "failures": []
    }
    
    schema = contract.get("schema", {})
    for col, props in schema.items():
        severity = props.get("severity", "CRITICAL").upper()
        # 1. Required Check
        if props.get("required"):
            results["metrics"]["total_checks"] += 1
            # Check if column even exists in the table first
            cols_in_table = [c[1] for c in conn.execute(f"PRAGMA table_info({dataset_id})").fetchall()]
            if col not in cols_in_table:
                if severity == "WARNING":
                    results["metrics"]["warned"] += 1
                    results["failures"].append({"check": f"missing_count({col}) = 0", "outcome": "warn", "details": "Column missing from data", "severity": "WARNING"})
                else:
                    results["status"] = "failed"
                    results["metrics"]["failed"] += 1
                    results["failures"].append({"check": f"missing_count({col}) = 0", "outcome": "fail", "details": "Column missing from data", "severity": "CRITICAL"})
                continue

            count = conn.execute(f"SELECT COUNT(*) FROM {dataset_id} WHERE \"{col}\" IS NULL").fetchone()[0]
            if count > 0:
                if severity == "WARNING":
                    results["metrics"]["warned"] += 1
                    results["failures"].append({"check": f"missing_count({col}) = 0", "outcome": "warn", "details": f"{count} nulls found", "severity": "WARNING"})
                else:
                    results["status"] = "failed"
                    results["metrics"]["failed"] += 1
                    results["failures"].append({"check": f"missing_count({col}) = 0", "outcome": "fail", "details": f"{count} nulls found", "severity": "CRITICAL"})
            else:
                results["metrics"]["passed"] += 1

        # 2. Uniqueness Check
        if props.get("unique"):
            results["metrics"]["total_checks"] += 1
            count = conn.execute(f"SELECT COUNT(*) FROM (SELECT \"{col}\" FROM {dataset_id} GROUP BY \"{col}\" HAVING COUNT(*) > 1)").fetchone()[0]
            if count > 0:
                results["status"] = "failed"
                results["metrics"]["failed"] += 1
                results["failures"].append({"check": f"duplicate_count({col}) = 0", "outcome": "fail", "details": f"Duplicates found"})
            else:
                results["metrics"]["passed"] += 1

        # 3. Numeric range checks
        if props.get("type") in ["number", "integer"]:
            if "minimum" in props:
                results["metrics"]["total_checks"] += 1
                val = props["minimum"]
                count = conn.execute(f"SELECT COUNT(*) FROM {dataset_id} WHERE \"{col}\" < {val}").fetchone()[0]
                if count > 0:
                    results["status"] = "failed"
                    results["metrics"]["failed"] += 1
                    results["failures"].append({"check": f"min({col}) >= {val}", "outcome": "fail", "details": f"{count} values out of range"})
                else:
                    results["metrics"]["passed"] += 1
            if "maximum" in props:
                results["metrics"]["total_checks"] += 1
                val = props["maximum"]
                count = conn.execute(f"SELECT COUNT(*) FROM {dataset_id} WHERE \"{col}\" > {val}").fetchone()[0]
                if count > 0:
                    results["status"] = "failed"
                    results["metrics"]["failed"] += 1
                    results["failures"].append({"check": f"max({col}) <= {val}", "outcome": "fail", "details": f"{count} values out of range"})
                else:
                    results["metrics"]["passed"] += 1

    return results

def _parse_failing_count(details: str) -> int:
    """Extract a row count from a failure details string like '42 nulls found'."""
    try:
        return int(details.split()[0])
    except (ValueError, IndexError):
        return 0

def run_validation(contract_path: str, data_path: str, output_path: str = None, mode: str = "AUDIT"):
    logger.info(f"Starting validation for {data_path} using {contract_path}")
    
    with open(contract_path, 'r') as f:
        contract = yaml.safe_load(f)
    
    contract_id = contract.get("id", "unknown")
    dataset_id = contract_id.replace("-", "_")
    
    # Calculate snapshot_id (sha256 of input file)
    sha256_hash = hashlib.sha256()
    with open(data_path, "rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    snapshot_id = sha256_hash.hexdigest()

    conn = duckdb.connect(database=':memory:')
    load_jsonl_to_duckdb(data_path, dataset_id, conn)
    
    if SODA_AVAILABLE:
        soda_checks_yaml = translate_contract_to_soda(contract, dataset_id)
        raw_results = run_soda_scan(conn, dataset_id, soda_checks_yaml)
    else:
        logger.warning("Soda-core not available. Falling back to DuckDB validation.")
        raw_results = run_duckdb_validation(conn, dataset_id, contract)
    
    # Map to specialized Challenge Schema
    final_report = {
        "report_id": str(uuid.uuid4()),
        "contract_id": contract_id,
        "snapshot_id": snapshot_id,
        "run_timestamp": datetime.now().isoformat() + "Z",
        "total_checks": raw_results["metrics"]["total_checks"],
        "passed": raw_results["metrics"]["passed"],
        "failed": raw_results["metrics"]["failed"],
        "warned": raw_results["metrics"].get("warned", 0),
        "errored": raw_results["metrics"]["error"],
        "results": []
    }

    for fail in raw_results["failures"]:
        # Logic to infer column name and check type for the report
        col_match = None
        for col in contract.get("schema", {}).keys():
            if col in fail["check"]:
                col_match = col
                break
        
        check_type = "structural"
        if any(x in fail["check"].lower() for x in ["min", "max", "avg"]):
            check_type = "range"
        
        status = "FAIL"
        if fail.get("outcome") == "warn":
            status = "WARN"

        final_report["results"].append({
            "check_id": f"{contract_id}.{fail['check']}",
            "column_name": col_match or "multiple",
            "check_type": check_type,
            "status": status,
            "actual_value": fail.get("details", "unknown"),
            "expected": "valid",
            "severity": fail.get("severity", "CRITICAL" if check_type == "structural" else "HIGH"),
            "records_failing": _parse_failing_count(fail.get("details", "")),
            "sample_failing": [],
            "message": f"Violation of contract clause: {fail['check']}"
        })

    if not output_path:
        output_path = f"validation_reports/validation_report_{contract_id}.json"
    
    with open(output_path, 'w') as f:
        json.dump(final_report, f, indent=2)
    
    passed = final_report["failed"] == 0 and final_report["errored"] == 0
    if passed:
        print(f"[PASS] [{mode}] Validation PASSED for {contract_id}")
    else:
        print(f"[FAIL] [{mode}] Validation FAILED for {contract_id}")
        print(f"Found {final_report['failed']} violation(s). Report saved to {output_path}")
        if mode == "WARN":
            print(f"[WARN] Review required before promoting data.")
        elif mode == "ENFORCE":
            print(f"[ENFORCE] Pipeline blocked. Fix violations before proceeding.")
            logger.error(f"ENFORCE mode: {final_report['failed']} failure(s) — exiting with code 1")
            sys.exit(1)

    logger.info(f"Validation complete. Status: {'PASS' if passed else 'FAIL'}")
    return final_report

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Data Contract Validation Runner")
    parser.add_argument("--contract", type=str, required=True, help="Path to Bitol YAML contract")
    parser.add_argument("--data", type=str, required=True, help="Path to JSONL data file")
    parser.add_argument("--output", type=str, help="Output report path")
    parser.add_argument("--mode", type=str, default="AUDIT",
                        choices=["AUDIT", "WARN", "ENFORCE"],
                        help="AUDIT: report only. WARN: print warnings. ENFORCE: exit(1) on failure.")
    args = parser.parse_args()

    try:
        run_validation(args.contract, args.data, args.output, mode=args.mode)
    except Exception as e:
        logger.error(f"Runner failed: {e}")
        print(f"CRITICAL ERROR: {e}")
