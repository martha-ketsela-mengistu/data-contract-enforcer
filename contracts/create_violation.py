"""
create_violation.py — Inject a confidence scale-change violation into week3 extractions.

Reads outputs/migrate/data/week3/extractions.jsonl, multiplies every
extracted_facts[].confidence value by 100 (0.87 → 87.0), and writes the
result to outputs/week3/extractions_violated.jsonl.

This simulates the scenario described in DOMAIN_NOTES.md Q2 / Q3:
  Week 3 Document Refinery unintentionally changes confidence from a
  probability fraction (0.0–1.0) to an integer percentage (0–100).

Run:
    python create_violation.py

Verify:
    python contracts/runner.py \
      --contract generated_contracts/week3_document_refinery_extractions.yaml \
      --data outputs/week3/extractions_violated.jsonl \
      --mode ENFORCE \
      --output validation_reports/violated.json
    # expected: FAIL on extracted_facts.confidence range check
"""

import json
import os

INPUT_PATH = "outputs/migrate/data/week3/extractions.jsonl"
OUTPUT_PATH = "outputs/week3/extractions_violated.jsonl"


def inject_scale_violation(input_path: str, output_path: str):
    records = []
    with open(input_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            for fact in record.get("extracted_facts", []):
                if isinstance(fact.get("confidence"), (int, float)):
                    # Scale 0.0–1.0 → 0–100 (the breaking change)
                    fact["confidence"] = round(fact["confidence"] * 100, 1)
            records.append(record)

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record) + "\n")

    print(f"Wrote {len(records)} violated records to {output_path}")
    # Quick sanity check — show sample confidence values
    sample = records[0].get("extracted_facts", [{}])[0].get("confidence", "N/A")
    print(f"Sample confidence after injection: {sample}  (expected > 1.0)")


if __name__ == "__main__":
    inject_scale_violation(INPUT_PATH, OUTPUT_PATH)
