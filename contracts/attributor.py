"""
attributor.py — Four-step ViolationAttributor pipeline.

Architecture (registry-first, per revised manual):
  Step 1 — Registry blast radius (PRIMARY source)
  Step 2 — Lineage transitive depth (ENRICHMENT only)
  Step 3 — Git blame + temporal decay scoring
  Step 4 — Write violation log entry to violations.jsonl

CLI:
    python contracts/attributor.py \
      --violation validation_reports/violated.json \
      --lineage outputs/migrate/data/week4/lineage_snapshots.json \
      --registry contract_registry/subscriptions.yaml \
      --output violation_log/violations.jsonl
"""

import argparse
import json
import os
import subprocess
import uuid
import yaml
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logging.basicConfig(
    filename="attributor.log",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Step 1 — Registry blast radius (PRIMARY)
# ---------------------------------------------------------------------------

def registry_blast_radius(
    contract_id: str,
    failing_field: str,
    registry_path: str,
) -> List[Dict[str, Any]]:
    """
    Query subscriptions.yaml for every subscription that depends on
    contract_id *and* has failing_field (or a parent path) listed as a
    breaking_field.

    Returns list of:
      {subscriber_id, contact, validation_mode, reason, breaking_field}
    """
    if not os.path.exists(registry_path):
        logger.warning(f"Registry not found: {registry_path}")
        return []

    with open(registry_path, "r", encoding="utf-8") as f:
        registry = yaml.safe_load(f)

    affected: List[Dict[str, Any]] = []
    for sub in registry.get("subscriptions", []):
        if sub.get("contract_id") != contract_id:
            continue
        for bf in sub.get("breaking_fields", []):
            bf_field = bf.get("field", "")
            # Match exact field or prefix (e.g. "extracted_facts" covers "extracted_facts.confidence")
            if failing_field == bf_field or failing_field.startswith(bf_field + ".") or bf_field.startswith(failing_field + "."):
                affected.append({
                    "subscriber_id": sub["subscriber_id"],
                    "contact": sub.get("contact", "unknown"),
                    "validation_mode": sub.get("validation_mode", "AUDIT"),
                    "reason": bf.get("reason", ""),
                    "breaking_field": bf_field,
                })
                break  # one match per subscription is enough

    logger.info(
        f"Registry blast radius for {contract_id}/{failing_field}: "
        f"{[s['subscriber_id'] for s in affected]}"
    )
    return affected


# ---------------------------------------------------------------------------
# Step 2 — Lineage transitive depth (ENRICHMENT only)
# ---------------------------------------------------------------------------

def _load_latest_snapshot(lineage_path: str) -> Optional[Dict]:
    """Load the latest snapshot from a JSON or JSONL lineage file."""
    if not os.path.exists(lineage_path):
        return None
    try:
        with open(lineage_path, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if not content:
            return None
        # Single JSON object or array
        if content.startswith("{") or content.startswith("["):
            try:
                data = json.loads(content)
                return data[-1] if isinstance(data, list) else data
            except json.JSONDecodeError:
                pass
        # JSONL — take the last non-empty line
        lines = [l for l in content.splitlines() if l.strip()]
        return json.loads(lines[-1])
    except Exception as e:
        logger.warning(f"Could not load lineage snapshot: {e}")
        return None


def _match_subscriber_nodes(subscriber_ids: List[str], snapshot: Dict) -> List[str]:
    """
    Find lineage node IDs that correspond to any of the given subscriber IDs.

    Matching strategy (in order):
      1. Exact match on node_id
      2. Any token from subscriber_id (split on '-') appears in node_id
      3. node_id contains the subscriber_id as a substring

    Returns deduplicated list of matched node IDs.
    """
    all_node_ids = [
        n.get("node_id", n.get("id", ""))
        for n in snapshot.get("nodes", [])
    ]
    matched = []
    for sub_id in subscriber_ids:
        tokens = set(sub_id.lower().split("-"))
        for node_id in all_node_ids:
            node_lower = node_id.lower()
            if (
                node_id == sub_id
                or sub_id in node_lower
                or any(t in node_lower for t in tokens if len(t) > 3)
            ):
                if node_id not in matched:
                    matched.append(node_id)
    logger.info(f"Subscriber-to-lineage node matches: {subscriber_ids} → {matched}")
    return matched


def compute_transitive_depth(
    subscriber_ids: List[str],
    lineage_path: str,
    max_depth: int = 2,
) -> Dict[str, Any]:
    """
    Forward BFS from registry subscriber nodes along PRODUCES / WRITES / CONSUMES
    edges in the lineage graph.

    Seeds are the registry subscribers (not the producer), so the result shows
    what is downstream of each subscriber — the true transitive blast radius.

    Returns:
      {seeds: [...], direct: [node_id, ...], transitive: [node_id, ...], max_depth: int}
    """
    snapshot = _load_latest_snapshot(lineage_path)
    if not snapshot:
        return {"seeds": subscriber_ids, "direct": [], "transitive": [], "max_depth": max_depth}

    seed_nodes = _match_subscriber_nodes(subscriber_ids, snapshot)

    edges = snapshot.get("edges", []) + snapshot.get("links", [])
    TRAVERSAL_RELS = {"PRODUCES", "WRITES", "CONSUMES", "IMPORTS"}

    # Build adjacency list
    adj: Dict[str, List[str]] = {}
    for edge in edges:
        src = edge.get("source", "")
        tgt = edge.get("target", "")
        rel = edge.get("relationship", edge.get("type", ""))
        if rel in TRAVERSAL_RELS:
            adj.setdefault(src, []).append(tgt)

    direct: List[str] = []
    transitive: List[str] = []
    visited: set = set(seed_nodes)
    queue: deque = deque([(n, 0) for n in seed_nodes])

    while queue:
        node, depth = queue.popleft()
        for neighbour in adj.get(node, []):
            if neighbour not in visited:
                visited.add(neighbour)
                if depth == 0:
                    direct.append(neighbour)
                else:
                    transitive.append(neighbour)
                if depth + 1 < max_depth:
                    queue.append((neighbour, depth + 1))

    logger.info(
        f"Lineage enrichment from subscribers {subscriber_ids} "
        f"(seeds={seed_nodes}): direct={direct}, transitive={transitive}"
    )
    return {"seeds": seed_nodes, "direct": direct, "transitive": transitive, "max_depth": max_depth}


# ---------------------------------------------------------------------------
# Step 3 — Git blame + temporal decay scoring
# ---------------------------------------------------------------------------

def get_recent_commits(
    file_path: str,
    repo_root: str = ".",
    days: int = 14,
) -> List[Dict[str, str]]:
    """
    Run git log --follow --since="N days ago" on file_path.
    Returns list of {hash, author_email, authored_at, subject}.
    """
    cmd = [
        "git", "-C", repo_root,
        "log", "--follow",
        f"--since={days} days ago",
        "--format=%H|%ae|%ai|%s",
        "--", file_path,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30
        )
        commits = []
        for line in result.stdout.strip().splitlines():
            if not line.strip():
                continue
            parts = line.split("|", 3)
            if len(parts) == 4:
                commits.append({
                    "hash": parts[0],
                    "author_email": parts[1],
                    "authored_at": parts[2].strip(),
                    "subject": parts[3],
                })
        return commits
    except Exception as e:
        logger.warning(f"git log failed for {file_path}: {e}")
        return []


def score_candidates(
    commits: List[Dict[str, str]],
    violation_ts: str,
    lineage_distance: int = 0,
) -> List[Dict[str, Any]]:
    """
    Score commits by temporal recency and lineage distance.

    score = max(0.0, 1.0 - (days_delta * 0.1) - (lineage_distance * 0.2))
    """
    try:
        v_ts = datetime.fromisoformat(violation_ts.replace("Z", "+00:00"))
    except Exception:
        v_ts = datetime.now(timezone.utc)

    scored = []
    for commit in commits:
        try:
            c_ts = datetime.fromisoformat(commit["authored_at"].replace(" ", "T"))
            if c_ts.tzinfo is None:
                c_ts = c_ts.replace(tzinfo=timezone.utc)
        except Exception:
            c_ts = v_ts

        days_delta = max(0.0, (v_ts - c_ts).total_seconds() / 86400.0)
        score = max(0.0, round(1.0 - (days_delta * 0.1) - (lineage_distance * 0.2), 4))
        scored.append({**commit, "days_delta": round(days_delta, 2), "score": score})

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored


# ---------------------------------------------------------------------------
# Step 4 — Write violation log entry
# ---------------------------------------------------------------------------

def write_violation(
    check_result: Dict[str, Any],
    registry_blast: List[Dict[str, Any]],
    lineage_enrichment: Dict[str, Any],
    blame_chain: List[Dict[str, Any]],
    out_path: str,
) -> Dict[str, Any]:
    """
    Assemble and append a violation log entry to violations.jsonl.

    blast_radius.source is ALWAYS "registry".
    """
    os.makedirs(os.path.dirname(out_path) if os.path.dirname(out_path) else ".", exist_ok=True)

    entry = {
        "violation_id": str(uuid.uuid4()),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "contract_id": check_result.get("contract_id", "unknown"),
        "check": {
            "check_id": check_result.get("check_id", ""),
            "column_name": check_result.get("column_name", ""),
            "check_type": check_result.get("check_type", ""),
            "status": check_result.get("status", "FAIL"),
            "actual_value": check_result.get("actual_value", ""),
            "records_failing": check_result.get("records_failing", 0),
            "message": check_result.get("message", ""),
        },
        "blast_radius": {
            "source": "registry",  # always registry-first
            "direct_subscribers": registry_blast,
            "transitive_nodes": lineage_enrichment.get("transitive", []),
            "lineage_direct": lineage_enrichment.get("direct", []),
        },
        "blame_chain": blame_chain,
    }

    with open(out_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")

    logger.info(f"Violation logged: {entry['violation_id']} → {out_path}")
    return entry


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def attribute_violations(
    violation_report_path: str,
    lineage_path: str,
    registry_path: str,
    out_path: str,
    repo_root: str = ".",
    git_days: int = 14,
    blame_file: Optional[str] = None,
):
    """
    Load a validation report and run the four-step attribution pipeline
    for every FAIL result found in it.
    """
    with open(violation_report_path, "r", encoding="utf-8") as f:
        report = json.load(f)

    contract_id = report.get("contract_id", "unknown")
    run_timestamp = report.get("run_timestamp", datetime.now(timezone.utc).isoformat())

    failures = [r for r in report.get("results", []) if r.get("status") == "FAIL"]
    if not failures:
        print(f"No FAIL results in {violation_report_path}. Nothing to attribute.")
        return []

    logged = []
    for result in failures:
        failing_field = result.get("column_name", "")
        print(f"\n--- Attributing violation: {result.get('check_id', '')} ---")

        # Step 1 — Registry blast radius (PRIMARY)
        registry_blast = registry_blast_radius(contract_id, failing_field, registry_path)
        print(f"  Step 1 — Registry subscribers affected: {[s['subscriber_id'] for s in registry_blast]}")

        # Step 2 — Lineage transitive depth (ENRICHMENT)
        # Seed BFS from registry subscribers, not the producer contract prefix
        subscriber_ids = [s["subscriber_id"] for s in registry_blast]
        lineage_enrichment = compute_transitive_depth(subscriber_ids, lineage_path)
        print(f"  Step 2 — Lineage seeds matched: {lineage_enrichment['seeds']}")
        print(f"  Step 2 — Lineage enrichment (direct): {lineage_enrichment['direct']}")

        # Step 3 — Git blame
        # blame_file is provided explicitly via CLI (e.g. create_violation.py).
        # Falls back to violation_report_path if not specified.
        source_file = blame_file if blame_file else violation_report_path
        commits = get_recent_commits(source_file, repo_root=repo_root, days=git_days)
        blame = score_candidates(commits, run_timestamp, lineage_distance=0)
        print(f"  Step 3 — Git blame candidates: {len(blame)}")

        # Step 4 — Write violation log
        check_result = {
            **result,
            "contract_id": contract_id,
        }
        entry = write_violation(check_result, registry_blast, lineage_enrichment, blame, out_path)
        logged.append(entry)
        print(f"  Step 4 — Logged violation_id: {entry['violation_id']}")

    print(f"\nDone. {len(logged)} violation(s) written to {out_path}")
    return logged


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ViolationAttributor — registry-first blast radius")
    parser.add_argument("--violation", required=True,
                        help="Path to validation report JSON (output of runner.py)")
    parser.add_argument("--lineage", required=True,
                        help="Path to lineage_snapshots.json for enrichment")
    parser.add_argument("--registry", required=True,
                        help="Path to contract_registry/subscriptions.yaml")
    parser.add_argument("--output", default="violation_log/violations.jsonl",
                        help="Output path for violations.jsonl (appended)")
    parser.add_argument("--repo-root", default=".",
                        help="Git repository root for git blame")
    parser.add_argument("--git-days", type=int, default=14,
                        help="Number of days back to search git history")
    parser.add_argument("--blame-file", default=None,
                        help="File to run git blame on (e.g. create_violation.py). "
                             "Defaults to the violation report path if not specified.")
    args = parser.parse_args()

    attribute_violations(
        violation_report_path=args.violation,
        lineage_path=args.lineage,
        registry_path=args.registry,
        out_path=args.output,
        repo_root=args.repo_root,
        git_days=args.git_days,
        blame_file=args.blame_file,
    )
