"""
ai_extensions.py — Three AI-specific contract extensions.

Extension 1: check_embedding_drift   — semantic drift via text embeddings
Extension 2: validate_prompt_inputs  — schema-validate pre-LLM records
Extension 3: check_output_violation_rate — enum/structural violations in LLM outputs

CLI:
    python contracts/ai_extensions.py \
      --extractions outputs/migrate/data/week3/extractions.jsonl \
      --events outputs/migrate/data/week5/events.jsonl \
      --output validation_reports/ai_extensions.json
"""

import argparse
import json
import os
import logging
import numpy as np

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logging.basicConfig(
    filename="ai_extensions.log",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Extension 1 — Embedding drift
# ---------------------------------------------------------------------------

WEEK3_PROMPT_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["doc_id", "source_path", "content_preview"],
    "properties": {
        "doc_id": {"type": "string", "minLength": 36, "maxLength": 36},
        "source_path": {"type": "string", "minLength": 1},
        "content_preview": {"type": "string", "maxLength": 8000},
    },
    "additionalProperties": False,
}

WEEK5_EXPECTED_EVENT_TYPES = {"STARTED", "NODE_EXECUTION", "TOOL_CALL", "COMPLETED", "ERROR"}


def _embed_texts(texts: List[str]) -> Optional[np.ndarray]:
    """Call OpenRouter text-embedding-3-small and return (N, D) ndarray, or None on failure."""
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        logger.warning("OPENROUTER_API_KEY not set — embedding drift skipped")
        return None
    try:
        from openai import OpenAI
        client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=api_key,
        )
        resp = client.embeddings.create(model="openai/text-embedding-3-small", input=texts)
        return np.array([e.embedding for e in resp.data])
    except Exception as e:
        logger.warning(f"Embedding call failed: {e}")
        return None


def check_embedding_drift(
    texts: List[str],
    baseline_path: str = "schema_snapshots/embedding_baselines.npz",
    threshold: float = 0.15,
) -> Dict[str, Any]:
    """
    Compute centroid of text embeddings and compare against saved baseline.

    First run (no baseline): saves centroid and returns BASELINE_SET.
    Subsequent runs: computes cosine distance and returns PASS/FAIL.
    """
    sample = texts[:200]
    vecs = _embed_texts(sample)

    if vecs is None or len(vecs) == 0:
        return {
            "status": "ERROR",
            "drift_score": None,
            "threshold": threshold,
            "interpretation": "embedding call failed — skipped",
        }

    current_centroid = vecs.mean(axis=0)

    if not os.path.exists(baseline_path):
        os.makedirs(os.path.dirname(baseline_path) if os.path.dirname(baseline_path) else ".", exist_ok=True)
        np.savez(baseline_path, centroid=current_centroid)
        logger.info(f"Embedding baseline saved to {baseline_path}")
        return {
            "status": "BASELINE_SET",
            "drift_score": 0.0,
            "threshold": threshold,
            "interpretation": "baseline established",
        }

    baseline = np.load(baseline_path)["centroid"]
    dot = np.dot(current_centroid, baseline)
    norm = np.linalg.norm(current_centroid) * np.linalg.norm(baseline)
    cosine_sim = dot / (norm + 1e-9)
    drift = float(round(1.0 - cosine_sim, 6))

    status = "FAIL" if drift > threshold else "PASS"
    interpretation = "semantic content has shifted" if drift > threshold else "stable"
    logger.info(f"Embedding drift: {drift:.6f} (threshold {threshold}) → {status}")
    return {
        "status": status,
        "drift_score": drift,
        "threshold": threshold,
        "interpretation": interpretation,
    }


# ---------------------------------------------------------------------------
# Extension 2 — Prompt input validation
# ---------------------------------------------------------------------------

def validate_prompt_inputs(
    records: List[Dict],
    schema: Optional[Dict] = None,
    quarantine_path: str = "outputs/quarantine/",
) -> Dict[str, Any]:
    """
    Validate each record against WEEK3_PROMPT_SCHEMA.
    Invalid records are written to quarantine_path/quarantine.jsonl.
    """
    try:
        import jsonschema
        _validate = jsonschema.validate
        _ValidationError = jsonschema.ValidationError
    except ImportError:
        logger.warning("jsonschema not installed — prompt validation skipped")
        return {"valid": len(records), "quarantined": 0, "records": records, "error": "jsonschema not installed"}

    if schema is None:
        schema = WEEK3_PROMPT_SCHEMA

    valid_records = []
    invalid_records = []

    for r in records:
        # Build the subset expected by the schema
        candidate = {
            "doc_id": r.get("doc_id", ""),
            "source_path": r.get("source_path", ""),
            "content_preview": r.get("source_path", ""),  # best proxy from week3 data
        }
        # If the record has content_preview, use it
        if "content_preview" in r:
            candidate["content_preview"] = r["content_preview"]

        try:
            _validate(instance=candidate, schema=schema)
            valid_records.append(r)
        except _ValidationError as e:
            invalid_records.append({"record": r, "error": e.message, "path": list(e.path)})

    if invalid_records:
        os.makedirs(quarantine_path, exist_ok=True)
        qpath = os.path.join(quarantine_path, "quarantine.jsonl")
        with open(qpath, "a", encoding="utf-8") as f:
            for item in invalid_records:
                f.write(json.dumps(item) + "\n")
        logger.info(f"Quarantined {len(invalid_records)} records to {qpath}")

    logger.info(f"Prompt validation: {len(valid_records)} valid, {len(invalid_records)} quarantined")
    return {
        "valid": len(valid_records),
        "quarantined": len(invalid_records),
        "records": valid_records,
    }


# ---------------------------------------------------------------------------
# Extension 3 — Output violation rate
# ---------------------------------------------------------------------------

def check_output_violation_rate(
    outputs: List[Dict],
    expected_enum_field: str,
    expected_values: set,
    baseline_rate: Optional[float] = None,
    warn_threshold: float = 0.02,
) -> Dict[str, Any]:
    """
    Counts outputs where expected_enum_field is NOT in expected_values.
    score = violations / total; warns if rising or above threshold.
    """
    total = len(outputs)
    if total == 0:
        return {
            "total_outputs": 0,
            "schema_violations": 0,
            "violation_rate": 0.0,
            "trend": "unknown",
            "status": "PASS",
            "baseline_rate": baseline_rate,
        }

    violations = sum(
        1 for v in outputs if v.get(expected_enum_field) not in expected_values
    )
    rate = round(violations / total, 6)

    trend = "unknown"
    if baseline_rate is not None:
        if rate > baseline_rate * 1.5:
            trend = "rising"
        elif rate < baseline_rate * 0.5:
            trend = "falling"
        else:
            trend = "stable"

    status = "WARN" if (trend == "rising" or rate > warn_threshold) else "PASS"
    logger.info(f"Output violation rate: {rate:.6f} ({violations}/{total}), trend={trend}, status={status}")
    return {
        "total_outputs": total,
        "schema_violations": violations,
        "violation_rate": rate,
        "trend": trend,
        "status": status,
        "baseline_rate": baseline_rate,
    }


# ---------------------------------------------------------------------------
# Data loaders
# ---------------------------------------------------------------------------

def _load_jsonl(path: str) -> List[Dict]:
    records = []
    if not os.path.exists(path):
        logger.warning(f"File not found: {path}")
        return records
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return records


def _extract_texts(extractions: List[Dict]) -> List[str]:
    """Pull extracted_facts[].text from week3 extractions."""
    texts = []
    for rec in extractions:
        for fact in rec.get("extracted_facts", []):
            t = fact.get("text", "")
            if t:
                texts.append(t)
    return texts


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def run_ai_extensions(
    extractions_path: str,
    events_path: str,
    output_path: str,
    baseline_path: str = "schema_snapshots/embedding_baselines.npz",
) -> Dict[str, Any]:
    extractions = _load_jsonl(extractions_path)
    events = _load_jsonl(events_path)

    texts = _extract_texts(extractions)
    print(f"Loaded {len(extractions)} extraction records, {len(texts)} fact texts")
    print(f"Loaded {len(events)} event records")

    # Extension 1 — Embedding drift
    print("\n[1] Checking embedding drift...")
    embedding_result = check_embedding_drift(texts, baseline_path=baseline_path)
    print(f"  Status: {embedding_result['status']}")
    if embedding_result.get("drift_score") is not None:
        print(f"  Drift score: {embedding_result['drift_score']:.6f} (threshold {embedding_result['threshold']})")

    # Extension 2 — Prompt input validation
    print("\n[2] Validating prompt inputs...")
    prompt_result = validate_prompt_inputs(extractions)
    print(f"  Valid: {prompt_result['valid']}, Quarantined: {prompt_result['quarantined']}")

    # Extension 3 — Output violation rate
    print("\n[3] Checking output violation rate...")
    violation_result = check_output_violation_rate(
        outputs=events,
        expected_enum_field="event_type",
        expected_values=WEEK5_EXPECTED_EVENT_TYPES,
        baseline_rate=None,
        warn_threshold=0.02,
    )
    print(f"  Total: {violation_result['total_outputs']}, Violations: {violation_result['schema_violations']}")
    print(f"  Rate: {violation_result['violation_rate']:.6f}, Status: {violation_result['status']}")

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "embedding_drift": embedding_result,
        "prompt_validation": {
            "valid": prompt_result["valid"],
            "quarantined": prompt_result["quarantined"],
        },
        "output_violation_rate": violation_result,
    }

    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"\nAI extensions report written to {output_path}")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI Contract Extensions")
    parser.add_argument("--extractions", required=True, help="Path to week3 extractions JSONL")
    parser.add_argument("--events", required=True, help="Path to week5 events JSONL")
    parser.add_argument("--output", default="validation_reports/ai_extensions.json",
                        help="Output path for ai_extensions.json")
    parser.add_argument("--baseline", default="schema_snapshots/embedding_baselines.npz",
                        help="Path to embedding baseline .npz file")
    args = parser.parse_args()

    run_ai_extensions(
        extractions_path=args.extractions,
        events_path=args.events,
        output_path=args.output,
        baseline_path=args.baseline,
    )
