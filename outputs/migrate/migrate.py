import json
import uuid
import os
import re
import glob
import hashlib
import statistics
from datetime import datetime, timezone

def generate_uuid():
    return str(uuid.uuid4())

def current_iso():
    return datetime.now(timezone.utc).isoformat()

def migrate_week3(input_path, output_path):
    if not os.path.exists(input_path): return
    with open(input_path, 'r') as infile, open(output_path, 'w') as outfile:
        for line in infile:
            if not line.strip(): continue
            data = json.loads(line)
            
            migrated = {
                "doc_id": generate_uuid(),
                "source_path": f"/unknown/{data.get('doc_id', 'unknown')}",
                "source_hash": hashlib.sha256(data.get('doc_id', 'unknown').encode()).hexdigest(),
                "extracted_facts": [],
                "entities": [],
                "extraction_model": "unknown",
                "processing_time_ms": int(data.get("processing_time", 0) * 1000),
                "token_count": {"input": 0, "output": 0},
                "extracted_at": current_iso()
            }
            
            fact = {
                "fact_id": generate_uuid(),
                "text": "Facts extracted with confidence " + str(data.get("confidence", 0)),
                "entity_refs": [],
                "confidence": float(data.get("confidence", 0.0)),
                "page_ref": data.get("page_number", 1),
                "source_excerpt": "unknown"
            }
            if data.get("error"):
                fact["text"] = "Error: " + str(data.get("error"))
                fact["confidence"] = 0.0
                
            migrated["extracted_facts"].append(fact)
            outfile.write(json.dumps(migrated) + '\n')

def migrate_week4(input_path, output_path):
    if not os.path.exists(input_path): return
    with open(input_path, 'r') as infile:
        data = json.load(infile)
        
    migrated = {
        "snapshot_id": generate_uuid(),
        "codebase_root": "/unknown",
        "git_commit": "unknown",
        "captured_at": current_iso(),
        "nodes": [],
        "edges": []
    }
    
    for n in data.get("nodes", []):
        migrated["nodes"].append({
            "node_id": str(n.get("id")),
            "type": "FILE",
            "label": str(n.get("id")),
            "metadata": {}
        })
        
    for e in data.get("links", []) + data.get("edges", []):
        migrated["edges"].append({
            "source": str(e.get("source")),
            "target": str(e.get("target")),
            "relationship": "IMPORTS",
            "confidence": 1.0
        })
        
    with open(output_path, 'w') as outfile:
        outfile.write(json.dumps(migrated) + '\n')

def migrate_week5(input_path, output_path):
    if not os.path.exists(input_path): return
    with open(input_path, 'r') as infile, open(output_path, 'w') as outfile:
        for line in infile:
            if not line.strip(): continue
            data = json.loads(line)
            
            ev_type_map = {
                "AgentSessionStarted": "STARTED",
                "AgentNodeExecuted": "NODE_EXECUTION",
                "AgentToolCalled": "TOOL_CALL",
                "AgentOutputWritten": "NODE_EXECUTION",
                "AgentSessionCompleted": "COMPLETED",
                "AgentSessionFailed": "ERROR"
            }
            
            payload = data.get("payload", {})
            migrated = {
                "event_id": generate_uuid(),
                "timestamp": data.get("timestamp", current_iso()),
                "session_id": data.get("session_id", "unknown"),
                "agent_id": payload.get("agent_id", "unknown_agent"),
                "event_type": ev_type_map.get(data.get("event_type"), "NODE_EXECUTION"),
                "payload": {}
            }
            
            if "node_name" in payload:
                migrated["payload"]["node_name"] = payload["node_name"]
            if "tool_name" in payload:
                migrated["payload"]["tool_name"] = payload["tool_name"]
            if "duration_ms" in payload:
                migrated["payload"]["duration_ms"] = payload["duration_ms"]
            elif "tool_duration_ms" in payload:
                migrated["payload"]["duration_ms"] = payload["tool_duration_ms"]
            elif "total_duration_ms" in payload:
                migrated["payload"]["duration_ms"] = payload["total_duration_ms"]
            else:
                migrated["payload"]["duration_ms"] = 0
                
            if payload.get("llm_tokens_input") is not None and payload.get("llm_tokens_output") is not None:
                migrated["payload"]["llm_tokens_used"] = payload["llm_tokens_input"] + payload["llm_tokens_output"]
            elif "total_tokens_used" in payload:
                 migrated["payload"]["llm_tokens_used"] = payload["total_tokens_used"]
                 
            if "error_message" in payload:
                migrated["payload"]["error_details"] = payload["error_message"]
                
            outfile.write(json.dumps(migrated) + '\n')

def migrate_traces(input_path, output_path):
    if not os.path.exists(input_path): return
    with open(input_path, 'r') as infile, open(output_path, 'w') as outfile:
        for line in infile:
            if not line.strip(): continue
            data = json.loads(line)
            
            migrated = {
                "id": generate_uuid(),
                "name": "unknown_chain",
                "run_type": "chain",
                "start_time": current_iso(),
                "end_time": current_iso(),
                "error": None,
                "inputs": data.get("inputs", {}),
                "outputs": data.get("outputs", {}),
                "parent_run_id": None,
                "session_id": data.get("inputs", {}).get("session_id") or generate_uuid(),
                "total_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_cost": 0.0,
                "tags": []
            }
            outfile.write(json.dumps(migrated) + '\n')

def _parse_audit_report_md(content: str) -> dict:
    """
    Parse an Automaton Auditor markdown report into structured fields.

    Handles two formats:
      - Simple: dimension → score + inline judge opinions (no cited-evidence subsections)
      - Rich:   dimension → score + judicial opinions with "  - **Cited Evidence:**" subsections
    """
    lines = content.split('\n')

    target_ref = ""
    overall_score = 0.0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("**Target Repo:**"):
            target_ref = stripped.split("**Target Repo:**", 1)[1].strip()
        elif stripped.startswith("**Overall Score:**"):
            score_str = stripped.split("**Overall Score:**", 1)[1].strip()
            try:
                overall_score = float(score_str.split("/")[0])
            except (ValueError, IndexError):
                overall_score = 0.0

    scores = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        # Level-3 heading = dimension (but not level-4 "#### Judicial Opinions")
        if re.match(r'^### [^#]', line):
            dim_name = line[4:].strip()
            dim_score = None
            judge_scores = []
            evidence_items = []
            notes_sentences = []
            in_cited = False

            i += 1
            while i < len(lines) and not re.match(r'^### [^#]', lines[i]):
                l = lines[i]

                # Overall dimension score
                m = re.match(r'[-*]\s+\*\*Score:\*\*\s+(\d+)', l)
                if m:
                    dim_score = int(m.group(1))
                    i += 1
                    continue

                # Inline judge opinion: "- **Defense:** (Score: N) text..."
                # Bold format is **Defense:** (colon inside asterisks)
                jm = re.match(r'[-*]\s+\*\*(Defense|Prosecutor|TechLead):\*\*\s+\(Score:\s*(\d+)\)\s*(.*)', l)
                if jm:
                    judge_scores.append(int(jm.group(2)))
                    opinion_text = jm.group(3).strip()
                    # First sentence as a note (cap length)
                    first_sentence = re.split(r'(?<=[.!?])\s', opinion_text)[0][:160]
                    notes_sentences.append(first_sentence)
                    in_cited = False
                    i += 1
                    continue

                # "  - **Cited Evidence:**" subsection marker
                if re.match(r'\s+[-*]\s+\*\*Cited Evidence:\*\*', l):
                    in_cited = True
                    i += 1
                    continue

                # Cited evidence bullet: "    - `text`" or "    - text"
                if in_cited:
                    em = re.match(r'\s{4,}[-*]\s+`?(.*?)`?\s*$', l)
                    if em and em.group(1).strip():
                        evidence_items.append(em.group(1).strip()[:200])
                        i += 1
                        continue
                    elif l.strip() and not l.strip().startswith('-') and not l.strip().startswith('#'):
                        # continuation line inside cited block — skip
                        i += 1
                        continue
                    else:
                        in_cited = False

                i += 1

            if dim_score is not None:
                # Confidence: 1 - normalised variance across judge scores
                if len(judge_scores) >= 2:
                    var = statistics.variance(judge_scores)
                    confidence = round(max(0.0, 1.0 - var / 16.0), 3)
                else:
                    confidence = 1.0

                scores[dim_name] = {
                    "score": dim_score,
                    "evidence": evidence_items[:5],
                    "notes": " | ".join(notes_sentences[:2]),
                    "_judge_scores": judge_scores,
                    "_confidence": confidence,
                }
        else:
            i += 1

    return {"target_ref": target_ref, "overall_score": overall_score, "scores": scores}


def migrate_week2(
    reports_dir: str,
    output_path: str,
    rubric_path: str = "contract_registry/automation_auditor_rubric.yaml",
):
    """
    Convert Automaton Auditor markdown reports → outputs/week2/verdicts.jsonl.

    Verdict schema (from practitioner manual):
      verdict_id, target_ref, rubric_id, rubric_version,
      scores{criterion→{score,evidence,notes}},
      overall_verdict (PASS|FAIL|WARN), overall_score, confidence, evaluated_at
    """
    if not os.path.isdir(reports_dir):
        print(f"migrate_week2: reports_dir not found: {reports_dir}")
        return

    # Compute rubric_id from the rubric file content
    rubric_id = "unknown"
    rubric_version = "1.0.0"
    if os.path.exists(rubric_path):
        with open(rubric_path, "rb") as f:
            rubric_id = hashlib.sha256(f.read()).hexdigest()

    md_files = sorted(glob.glob(os.path.join(reports_dir, "*.md")))
    if not md_files:
        print(f"migrate_week2: no .md files in {reports_dir}")
        return

    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
    written = 0
    with open(output_path, "w", encoding="utf-8") as outfile:
        for md_path in md_files:
            with open(md_path, "r", encoding="utf-8") as f:
                content = f.read()

            parsed = _parse_audit_report_md(content)
            overall_score = parsed["overall_score"]

            if overall_score >= 4.0:
                verdict = "PASS"
            elif overall_score >= 2.5:
                verdict = "WARN"
            else:
                verdict = "FAIL"

            # Overall confidence: mean of per-dimension confidences
            per_dim_conf = [
                v["_confidence"]
                for v in parsed["scores"].values()
                if "_confidence" in v
            ]
            overall_conf = round(
                sum(per_dim_conf) / len(per_dim_conf) if per_dim_conf else 1.0, 3
            )

            # Strip internal keys before writing
            clean_scores = {
                k: {"score": v["score"], "evidence": v["evidence"], "notes": v["notes"]}
                for k, v in parsed["scores"].items()
            }

            record = {
                "verdict_id": generate_uuid(),
                "target_ref": parsed["target_ref"],
                "rubric_id": rubric_id,
                "rubric_version": rubric_version,
                "scores": clean_scores,
                "overall_verdict": verdict,
                "overall_score": overall_score,
                "confidence": overall_conf,
                "evaluated_at": current_iso(),
            }
            outfile.write(json.dumps(record) + "\n")
            written += 1

    print(f"migrate_week2: wrote {written} verdicts to {output_path}")


def migrate_lineage_graph(
    lineage_graph_path: str,
    output_path: str,
    codebase_root: str = "/projects/document-intelligence-refinery",
    git_commit: str = "unknown",
):
    """
    Convert brownfield-cartographer lineage_graph.json (NetworkX format)
    → outputs/week4/lineage_snapshots.jsonl (contract snapshot format).

    Source node format:  {"id": "variable_name"}
    Source edge format:  {"source": "...", "target": "...", "type": "python", "file_path": "..."}

    Target format (week4 contract schema):
      snapshot_id, codebase_root, git_commit, captured_at,
      nodes[{node_id, type, label, metadata}],
      edges[{source, target, relationship, confidence}]
    """
    if not os.path.exists(lineage_graph_path):
        print(f"migrate_lineage_graph: file not found: {lineage_graph_path}")
        return

    with open(lineage_graph_path, "r", encoding="utf-8") as f:
        graph = json.load(f)

    raw_nodes = graph.get("nodes", [])
    raw_edges = graph.get("edges", graph.get("links", []))

    nodes = []
    for n in raw_nodes:
        node_id_raw = str(n.get("id", n.get("node_id", "")))
        nodes.append({
            "node_id": f"variable::{node_id_raw}",
            "type": "FILE",
            "label": node_id_raw,
            "metadata": {
                "source": "brownfield-cartographer",
                "node_type": n.get("type", "data"),
            },
        })

    edges = []
    for e in raw_edges:
        src_raw = str(e.get("source", ""))
        tgt_raw = str(e.get("target", ""))
        edges.append({
            "source": f"variable::{src_raw}",
            "target": f"variable::{tgt_raw}",
            "relationship": "PRODUCES",
            "confidence": 1.0,
            "metadata": {
                "file_path": e.get("file_path", ""),
                "edge_type": e.get("type", ""),
            },
        })

    snapshot = {
        "snapshot_id": generate_uuid(),
        "codebase_root": codebase_root,
        "git_commit": git_commit,
        "captured_at": current_iso(),
        "nodes": nodes,
        "edges": edges,
    }

    out_dir = os.path.dirname(output_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(json.dumps(snapshot) + "\n")

    print(f"migrate_lineage_graph: {len(nodes)} nodes, {len(edges)} edges -> {output_path}")


if __name__ == "__main__":
    os.makedirs('outputs/migrate/data/traces', exist_ok=True)
    os.makedirs('outputs/migrate/data/week2', exist_ok=True)
    os.makedirs('outputs/migrate/data/week3', exist_ok=True)
    os.makedirs('outputs/migrate/data/week4', exist_ok=True)
    os.makedirs('outputs/migrate/data/week5', exist_ok=True)
    os.makedirs('outputs/week1', exist_ok=True)
    os.makedirs('outputs/week2', exist_ok=True)

    # Run the migrations
    migrate_traces('outputs/traces/runs.jsonl', 'outputs/migrate/data/traces/runs.jsonl')

    migrate_week2(
        reports_dir='g:/projects/automation-auditor/audit/report_onself_generated',
        output_path='outputs/week2/verdicts.jsonl',
        rubric_path='contract_registry/automation_auditor_rubric.yaml',
    )

    migrate_week3('outputs/week3/extractions.jsonl', 'outputs/migrate/data/week3/extractions.jsonl')

    # Prefer brownfield-cartographer lineage graph; fall back to legacy snapshot
    _bc_lineage = (
        'g:/projects/brownfield-cartographer/.cartography'
        '/document-intelligence-refinery_99854a45/lineage_graph.json'
    )
    if os.path.exists(_bc_lineage):
        migrate_lineage_graph(
            lineage_graph_path=_bc_lineage,
            output_path='outputs/week4/lineage_snapshots.jsonl',
            codebase_root='g:/projects/document-intelligence-refinery',
        )
    else:
        migrate_week4('outputs/week4/lineage_snapshots.json', 'outputs/migrate/data/week4/lineage_snapshots.json')

    migrate_week5('outputs/week5/events.jsonl', 'outputs/migrate/data/week5/events.jsonl')
    print("Migration complete.")
