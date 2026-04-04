"""
schema_analyzer.py — SchemaEvolutionAnalyzer

Diffs two schema snapshots stored under schema_snapshots/{contract_id}/
and classifies each change as BREAKING or COMPATIBLE.

CLI:
    python contracts/schema_analyzer.py \
      --contract-id week3-document-refinery-extractions \
      --output validation_reports/schema_evolution.json
"""

import argparse
import json
import os
import glob
import yaml
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logging.basicConfig(
    filename="schema_analyzer.log",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Snapshot loading
# ---------------------------------------------------------------------------

def load_snapshots(contract_id: str, snapshots_dir: str = "schema_snapshots") -> Tuple[Dict, Dict]:
    """
    Load the two most recent snapshots for contract_id.
    Returns (old_snapshot, new_snapshot) as dicts of field→props.
    Raises ValueError if fewer than 2 snapshots exist.
    """
    contract_dir = os.path.join(snapshots_dir, contract_id)
    if not os.path.isdir(contract_dir):
        raise ValueError(f"No snapshot directory found: {contract_dir}")

    files = sorted(glob.glob(os.path.join(contract_dir, "*.yaml")))
    if len(files) < 2:
        raise ValueError(
            f"Need at least 2 snapshots in {contract_dir}, found {len(files)}. "
            "Run the generator on clean data then on violated data to create two snapshots."
        )

    def _load(path: str) -> Dict:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    old_doc = _load(files[-2])
    new_doc = _load(files[-1])
    logger.info(f"Loaded snapshots: {os.path.basename(files[-2])} -> {os.path.basename(files[-1])}")
    return old_doc, new_doc


def _schema_fields(doc: Dict) -> Dict[str, Dict]:
    return doc.get("schema", {}) or {}


# ---------------------------------------------------------------------------
# Change classification
# ---------------------------------------------------------------------------

def classify_change(
    field: str,
    old_clause: Optional[Dict],
    new_clause: Optional[Dict],
) -> Dict[str, str]:
    """
    Classify a single field change as BREAKING or COMPATIBLE.

    Returns {"field": field, "classification": ..., "reason": ...}
    """
    if old_clause is None and new_clause is not None:
        if new_clause.get("required"):
            return {
                "field": field,
                "classification": "BREAKING",
                "reason": f"New required field added — consumers must handle it",
            }
        return {
            "field": field,
            "classification": "COMPATIBLE",
            "reason": "New optional field added — backward safe",
        }

    if new_clause is None and old_clause is not None:
        return {
            "field": field,
            "classification": "BREAKING",
            "reason": "Field removed — consumers reading it will fail",
        }

    # Both exist — compare properties
    old_type = old_clause.get("type")
    new_type = new_clause.get("type")
    if old_type != new_type:
        return {
            "field": field,
            "classification": "BREAKING",
            "reason": f"Type changed: {old_type} -> {new_type}",
        }

    old_max = old_clause.get("maximum")
    new_max = new_clause.get("maximum")
    if old_max is not None and new_max is not None and new_max != old_max:
        direction = "widened" if new_max > old_max else "narrowed"
        return {
            "field": field,
            "classification": "BREAKING",
            "reason": f"Range change maximum {old_max} -> {new_max} ({direction})",
        }

    old_min = old_clause.get("minimum")
    new_min = new_clause.get("minimum")
    if old_min is not None and new_min is not None and new_min != old_min:
        direction = "tightened" if new_min > old_min else "relaxed"
        return {
            "field": field,
            "classification": "BREAKING",
            "reason": f"Range change minimum {old_min} -> {new_min} ({direction})",
        }

    old_enum = set(old_clause.get("enum", []) or [])
    new_enum = set(new_clause.get("enum", []) or [])
    removed = old_enum - new_enum
    added = new_enum - old_enum
    if removed:
        return {
            "field": field,
            "classification": "BREAKING",
            "reason": f"Enum values removed: {sorted(removed)} — valid values no longer accepted",
        }
    if added:
        return {
            "field": field,
            "classification": "COMPATIBLE",
            "reason": f"Enum values added: {sorted(added)} — more values accepted, backward safe",
        }

    old_req = bool(old_clause.get("required"))
    new_req = bool(new_clause.get("required"))
    if not old_req and new_req:
        return {
            "field": field,
            "classification": "BREAKING",
            "reason": "Field changed from optional to required",
        }
    if old_req and not new_req:
        return {
            "field": field,
            "classification": "COMPATIBLE",
            "reason": "Field changed from required to optional — backward safe",
        }

    return {
        "field": field,
        "classification": "COMPATIBLE",
        "reason": "No material change",
    }


# ---------------------------------------------------------------------------
# Diff engine
# ---------------------------------------------------------------------------

def diff_snapshots(old_doc: Dict, new_doc: Dict) -> List[Dict[str, str]]:
    """
    Diff two contract documents field-by-field.
    Returns list of change records (only non-COMPATIBLE or all, including COMPATIBLE).
    """
    old_schema = _schema_fields(old_doc)
    new_schema = _schema_fields(new_doc)

    all_fields = sorted(set(old_schema) | set(new_schema))
    changes = []
    for field in all_fields:
        result = classify_change(field, old_schema.get(field), new_schema.get(field))
        changes.append(result)

    return changes


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def analyze_schema_evolution(
    contract_id: str,
    output_path: str,
    snapshots_dir: str = "schema_snapshots",
) -> Dict[str, Any]:
    old_doc, new_doc = load_snapshots(contract_id, snapshots_dir)
    changes = diff_snapshots(old_doc, new_doc)

    breaking = [c for c in changes if c["classification"] == "BREAKING"]
    compatible = [c for c in changes if c["classification"] == "COMPATIBLE"]

    report = {
        "contract_id": contract_id,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "old_snapshot": old_doc.get("info", {}),
        "new_snapshot": new_doc.get("info", {}),
        "changes": changes,
        "breaking_count": len(breaking),
        "compatible_count": len(compatible),
        "verdict": "BREAKING" if breaking else "COMPATIBLE",
    }

    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"Schema evolution analysis: {report['verdict']}")
    print(f"  Breaking changes: {len(breaking)}")
    print(f"  Compatible changes: {len(compatible)}")
    for c in breaking:
        print(f"  [BREAKING] {c['field']}: {c['reason']}")
    print(f"Report written to {output_path}")

    logger.info(f"Schema analysis complete for {contract_id}: {report['verdict']}, {len(breaking)} breaking")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SchemaEvolutionAnalyzer — diff two contract snapshots")
    parser.add_argument("--contract-id", required=True, help="Contract ID (subdirectory under schema_snapshots/)")
    parser.add_argument("--output", default="validation_reports/schema_evolution.json",
                        help="Output path for schema_evolution.json")
    parser.add_argument("--snapshots-dir", default="schema_snapshots",
                        help="Root directory containing per-contract snapshot directories")
    args = parser.parse_args()

    analyze_schema_evolution(
        contract_id=args.contract_id,
        output_path=args.output,
        snapshots_dir=args.snapshots_dir,
    )
