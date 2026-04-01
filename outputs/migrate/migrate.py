import json
import uuid
import os
import hashlib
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

if __name__ == "__main__":
    os.makedirs('outputs/migrate/data/traces', exist_ok=True)
    os.makedirs('outputs/migrate/data/week3', exist_ok=True)
    os.makedirs('outputs/migrate/data/week4', exist_ok=True)
    os.makedirs('outputs/migrate/data/week5', exist_ok=True)
    os.makedirs('outputs/week1', exist_ok=True)
    os.makedirs('outputs/week2', exist_ok=True)
    
    # Run the migrations
    migrate_traces('outputs/traces/runs.jsonl', 'outputs/migrate/data/traces/runs.jsonl')
    migrate_week3('outputs/week3/extractions.jsonl', 'outputs/migrate/data/week3/extractions.jsonl')
    migrate_week4('outputs/week4/lineage_snapshots.json', 'outputs/migrate/data/week4/lineage_snapshots.json')
    migrate_week5('outputs/week5/events.jsonl', 'outputs/migrate/data/week5/events.jsonl')
    print("Migration complete, outputs written to outputs/migrate/data/")
