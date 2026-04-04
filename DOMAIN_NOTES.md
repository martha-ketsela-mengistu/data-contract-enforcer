# Domain Notes: Data Contract Enforcement

## Overview
This document outlines the deviations observed between the existing system outputs (Weeks 1-5) and the canonical schemas defined in the Data Contract Enforcer documentation.

## Deviations by System

### Week 3: Extraction Results (`outputs/week3/extractions.jsonl`)
- **Missing Fields**:
  - `source_path` completely missing.
  - `source_hash` completely missing.
  - `entities` completely missing.
  - `extraction_model` completely missing.
  - `token_count` completely missing.
  - `extracted_at` missing.
- **Malformed Fields**:
  - `doc_id` is a string filename instead of a UUIDv4.
  - `extracted_facts` structure is flattened instead of being a list of fact objects. The file contains flat keys (`strategy_used`, `confidence`, `processing_time`, `cost_estimate`, `error`) instead of the required nested items.
  - `processing_time_ms` is represented as `processing_time` (float in seconds) instead of an integer in milliseconds.
- **Extraneous Fields**:
  - `page_number` is present at the top level instead of being inside facts as `page_ref`.
  - `cost_estimate`, `strategy_used`, `error` flat fields are present.

### Week 4: Lineage Snapshots (`outputs/week4/lineage_snapshots.json`)
- **Format Deviation**: Provided as a single JSON object containing a network dump instead of the required JSONL format (one snapshot per line).
- **Missing Fields**: Top-level `snapshot_id`, `codebase_root`, `git_commit`, and `captured_at`.
- **Malformed Fields**:
  - `nodes` elements only have an `id`. Required fields `node_id`, `type`, `label`, and `metadata` are missing.
  - `edges` define `source` and `target` using simple IDs, but lack the expected structure (`type::path`).
  - `edges` uses `type` instead of `relationship`.
  - Missing `confidence` in edges.
- **Extraneous Fields**: Includes graph-level fields like `directed`, `multigraph`, `graph`, and `file_path` on edges.

### Week 5: Agent Event Stream (`outputs/week5/events.jsonl`)
- **Missing Fields**:
  - Top-level `event_id` is missing.
  - Top-level `agent_id` is missing (it is nested in some payloads).
- **Malformed Fields**:
  - `event_type` uses non-canonical values (e.g., `AgentSessionStarted`, `AgentNodeExecuted` instead of `STARTED`, `NODE_EXECUTION`).
  - `payload` uses varying schemas instead of the standardized fields (`llm_tokens_used`, `error_details`, `duration_ms`, `node_name`, `tool_name`).
- **Extraneous Fields**:
  - `event_version` is present at the top level.

### Traces: LangSmith Traces (`outputs/traces/runs.jsonl`)
- **Missing Fields**:
  - Top-level `id` (UUIDv4) missing.
  - Top-level `name` missing.
  - Top-level `run_type` missing.
  - Top-level `start_time` and `end_time` missing.
  - Token and cost metrics (`total_tokens`, `prompt_tokens`, `completion_tokens`, `total_cost`) are completely absent.
  - Top-level `parent_run_id` missing.
  - `tags` array missing.
- **Malformed Fields**:
  - `error` is nested as an empty list inside `inputs` and `outputs` instead of being a top-level string or null.
  - `session_id` is nested inside `inputs` and `outputs` instead of top-level.
- **Extraneous Fields**:
  - Contains undocumented `metadata` object with unexpected structure.

## Migration Strategy
A migration script (`outputs/migrate/migrate.py`) has been developed to map existing erroneous outputs into the canonical schema where possible. The script handles missing and malformed data by generating defaults (like UUIDs) and performing schema transformations.

### Divergence Rationale
As documented in the *Deviations by System* section, the exact implementations from earlier weeks drifted considerably from the canonical target. Much of this divergence was due to ad-hoc evolution of output formats without centralized, automated contract enforcement—demonstrating precisely why the Week 7 enforcer is necessary.

## Phase 0: Domain Reconnaissance

### Backward-Compatible vs. Breaking Schema Changes
**Backward-compatible changes** occur when a schema is updated in a way that downstream consumers reading the data using an older schema specification do not encounter errors or missing required data. Essentially, the old readers can still successfully parse the new data.

Examples of Backward-Compatible changes (from our systems):
1. **Adding an optional field**: If `outputs/week3/extractions.jsonl` added a new optional `author_name` string field at the top level, existing downstream tools would simply ignore it and continue extracting the core document data.
2. **Broadening an enum type**: If `AgentSessionStarted` in `outputs/week5/events.jsonl` added a new status enum value like `AgentSessionPaused` (assuming the reader only logs the string and doesn't explode on unknown enums, though strictly in some rigid systems it might be breaking—but generally adding states is forward-evolving if the reader applies logical defaults). *Better example:* If `outputs/week4/lineage_snapshots.jsonl` added a new edge type `CAUSES` alongside `IMPORTS`, old systems filtering only for `IMPORTS` would safely ignore the new edges.
3. **Changing a field's precision but maintaining its type**: Changing `confidence` in `outputs/week3/extractions.jsonl` from a single-precision float to a double-precision float would not break standard JSON parsers reading confidence values.

**Breaking schema changes** happen when modifications break downstream consumers who rely on the old schema architecture—such as removing required fields, renaming fields, or fundamentally changing types.

Examples of Breaking changes (from our systems):
1. **Changing data types for existing fields**: The divergence in `outputs/week3/extractions.jsonl` where `processing_time_ms` (expected integer) became `processing_time` (recorded as a float in seconds). A consumer enforcing integer type parsing will immediately crash with a type error.
2. **Flattening or nesting established structures**: In `outputs/week3/extractions.jsonl`, the canonical target expects `extracted_facts` as an array of nested objects (`{"fact_id", "text", ...}`). The implementation wrote these properties as flattened top-level keys (`"strategy_used", "confidence"`). A consumer expecting to iterate over `extracted_facts` will fail.
3. **Removing or renaming core entity identifiers**: The `outputs/traces/runs.jsonl` missing the top-level `id` (UUIDv4) and nesting `session_id` inside inputs/outputs. A consumer joining traces based on top-level `id` will null-reference error.

### Question 2: The Confidence Scale Change
**Scenario:** The Week 3 Document Refinery's `confidence` field is defined as a float between 0.0 and 1.0. An update unintentionally changes it to an integer scale of 0–100.

**Failure Trace to Week 4 Cartographer:**
The Week 4 Cartographer ingests Week 3 extraction records (`doc_id` and `extracted_facts`) to construct the lineage graph, embedding the facts as metadata and assigning edges derived from extraction confidences. If the cartographer expects a probabilistic weight bounded by 1.0, receiving an integer like `85` instead of `0.85` will yield `confidence = 85.0`. 
1. The Cartographer serializes the out-of-bounds `85.0` into the `edges.confidence` fields in `outputs/week4/lineage_snapshots.jsonl`.
2. Downstream algorithms (like the ViolationAttributor) rely on these confidence values to calculate probabilistic blame chains. The math `1.0 - (days * 0.1)` implicitly assumes standard probabilities. A confidence of 85.0 causes drastic overflow errors, mathematically skewing the blast radius logic and crashing the attribution pipeline entirely because `85.0` violates the expected boundary conditions of standard graphing algorithms.

**Preventative Data Contract Clause (Bitol YAML):**
```yaml
schema:
  extracted_facts:
    type: array
    items:
      confidence:
        type: number
        minimum: 0.0
        maximum: 1.0
        required: true
        description: "Must be a probability fraction (0.0 to 1.0), not a percentage."
```

### Question 3: Blame Chain Traversal Logic
**Scenario:** The Data Contract Enforcer detects a contract violation in a schema field. It attributes the violation using a **registry-first** model: the ContractRegistry is the primary source for blast radius, and the lineage graph provides enrichment only.

**Architectural Correction (revised manual):** The original design traversed the lineage graph first to determine blast radius. The correct model reverses this priority. The lineage graph only covers systems you built — it cannot represent external subscribers. The ContractRegistry (`contract_registry/subscriptions.yaml`) is the authoritative source because subscribers explicitly declared their dependency there.

**Procedure:**
1. **Violation Detection:** The ValidationRunner flags a specific schema column (e.g., `extracted_facts.confidence`) as `FAIL` and writes a validation report.
2. **Step 1 — Registry blast radius query (PRIMARY):** The ViolationAttributor queries `contract_registry/subscriptions.yaml` for all subscriptions matching the violated `contract_id`. For each subscription, it checks whether the failing field matches any `breaking_fields` entry. The matched subscribers form the direct blast radius. `blast_radius.source` is always set to `"registry"`.
3. **Step 2 — Lineage transitive depth (ENRICHMENT ONLY):** The attributor runs a forward BFS from the producer node along `PRODUCES`, `WRITES`, and `CONSUMES` edges in the lineage graph (max depth 2). This computes how many hops downstream the contamination travels within systems visible in the graph. This enriches the registry result — it does not replace it.
4. **Step 3 — Git blame for cause attribution:** For each upstream file node, the Enforcer runs `git log --follow --since="14 days ago" --format=%H|%ae|%ai|%s -- <file>` to surface recent commits. Each commit is scored using temporal decay: `score = max(0.0, 1.0 - (days_delta * 0.1) - (lineage_distance * 0.2))`.
5. **Step 4 — Write violation log:** The violation entry is written to `violation_log/violations.jsonl` with: `blast_radius.source = "registry"`, `blast_radius.direct_subscribers` from Step 2, `blast_radius.transitive_nodes` from Step 3 (lineage enrichment), and `blame_chain` from Step 4.

**Why this matters across trust tiers:** At Tier 1 (this project), both registry and lineage graph are available. At Tier 2 (multi-team company), the registry is the only source that spans team boundaries — lineage is limited to your own systems. At Tier 3 (cross-company), the registry subscriber count is all you have. The ViolationAttributor code is identical across all three tiers; only the registry data changes.

### Question 4: Data Contract for LangSmith Trace Records
Below is a Bitol-compatible YAML data contract defining the rules for `outputs/traces/runs.jsonl`. It includes a structural check on the `id`, a statistical check on `total_cost`, and an AI-specific evaluation of token distributions and schema violation ratios.

```yaml
kind: DataContract
apiVersion: v3.0.0
id: langsmith-traces-contract
info:
  title: LangSmith Trace Export Records
  version: 1.0.0
  owner: ai-platform-team
servers:
  local:
    type: local
    path: outputs/traces/runs.jsonl
    format: jsonl
schema:
  # Structural Clause: Enforcing UUID layout and runtime enums
  id:
    type: string
    format: uuid
    required: true
    unique: true
  run_type:
    type: string
    enum: [llm, chain, tool, retriever, embedding]
    required: true
quality:
  type: SodaChecks
  specification:
    checks for traces:
      # Statistical Clause: Cost cannot be negative, and anomalies in max completion tokens
      - min(total_cost) >= 0.0
      - max(completion_tokens) < 4000
ai_extensions:
  # AI-Specific Clause: Tracking LLM schema validity and token logic
  schema_validation:
    target_metric: output_schema_violation_rate
    condition: "< 0.05"
  token_consistency:
    expression: total_tokens == prompt_tokens + completion_tokens
```

### Question 5: Production Failure Modes & Contract Staleness
**The Most Common Failure Mode:**
The pervasive failure mode for contract enforcement in production pipelines is **alert fatigue leading to silent deprecation.** Data engineers configure strict rules, and when rapid agile development triggers false positives or acceptable breaking changes, the pipeline blocks CI/CD. To maintain velocity, engineers hard-code bypasses, disable the contract enforcer, or ignore the alerts.

**Why Contracts Get Stale:**
Data contracts get stale because they are conventionally implemented as static, out-of-band YAML files manually written by engineers. When a developer modifies python code yielding a new JSON structure, the disconnected downstream contract YAML remains untouched. The documentation completely drifts from the runtime reality, making the validations obsolete.

**How Our Architecture Prevents This:**
1. **Automated Synthesis:** Our `ContractGenerator` eliminates manual staleness by statistically inferring and generating the baseline contracts directly from live system artifacts leveraging `ydata-profiling` and LLMs. The contract is derived from reality, not aspirations.
2. **Schema Evolution Analyzer:** Instead of just breaking, our pipeline maintains temporal `schema_snapshots`. When a drift occurs, the analyzer intelligently classifies it into the Confluent taxonomy (backward vs. breaking). It generates a precise regression and rollback plan, turning opaque pipeline failures into actionable integration tasks.
3. **Automated Blame & Blast-Radius:** The `ViolationAttributor` ties the failure back to the exact code commit traversing the Week 4 Lineage Graph. Instead of throwing an anonymous "Type Error", the system tags the specific developer who modified the schema, preventing the tragedy of the commons where no one claims ownership of the drift.
