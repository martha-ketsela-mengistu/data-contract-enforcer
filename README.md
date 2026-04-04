# Data Contract Enforcer

Automated data contract validation, violation attribution, and schema evolution analysis for AI pipelines. Built on the [Bitol](https://bitol.io) data contract standard.

## What it does

Given a JSONL data file and a registered contract, the enforcer:

1. **Generates** a Bitol YAML contract + dbt schema from data (with date-stamped snapshots)
2. **Validates** data against the contract in AUDIT / WARN / ENFORCE modes
3. **Attributes** violations to downstream subscribers via registry blast radius + git blame
4. **Analyzes** schema evolution between snapshots (BREAKING vs COMPATIBLE classification)
5. **Checks AI extensions** — embedding drift, prompt input validation, output violation rate
6. **Reports** everything as a JSON + PDF enforcer report with a data health score

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```bash
git clone <repo>
cd data-contract-enforcer

# Install dependencies
uv sync

# Copy and fill in your OpenRouter API key
cp .env.example .env
# Edit .env: OPENROUTER_API_KEY=sk-or-v1-...
```

## Quick start

```bash
# 1. Generate a contract from data
uv run python contracts/generator.py \
  --source outputs/migrate/data/week3/extractions.jsonl \
  --output generated_contracts \
  --contract-id week3-document-refinery-extractions \
  --registry contract_registry/subscriptions.yaml

# 2. Validate clean data
uv run python contracts/runner.py \
  --contract generated_contracts/week3_document_refinery_extractions_YYYYMMDD.yaml \
  --data outputs/migrate/data/week3/extractions.jsonl \
  --mode AUDIT

# 3. Validate violated data (shows confidence scale bug)
uv run python contracts/runner.py \
  --contract generated_contracts/week3_document_refinery_extractions_YYYYMMDD.yaml \
  --data outputs/week3/extractions_violated.jsonl \
  --output validation_reports/week3_violated.json \
  --mode AUDIT

# 4. Attribute violation → blast radius + git blame
uv run python contracts/attributor.py \
  --violation validation_reports/week3_violated.json \
  --lineage outputs/week4/lineage_snapshots.jsonl \
  --registry contract_registry/subscriptions.yaml \
  --output violation_log/violations.jsonl \
  --repo-root . \
  --blame-file outputs/week3/extractions_violated.jsonl

# 5. Schema evolution diff
uv run python contracts/schema_analyzer.py \
  --contract-id week3-document-refinery-extractions \
  --output validation_reports/schema_evolution.json

# 6. AI extensions (embedding drift, prompt validation, output violation rate)
uv run python contracts/ai_extensions.py \
  --extractions outputs/migrate/data/week3/extractions.jsonl \
  --events outputs/migrate/data/week5/events.jsonl \
  --output validation_reports/ai_extensions.json

# 7. Generate enforcer report (JSON + PDF)
uv run python contracts/report_generator.py \
  --output enforcer_report/report_data.json \
  --reports-dir validation_reports \
  --violations-log violation_log/violations.jsonl \
  --ai-extensions validation_reports/ai_extensions.json \
  --registry contract_registry/subscriptions.yaml
```

## Project structure

```
contracts/
  generator.py        # Infer schema → Bitol YAML + dbt YAML + snapshot
  runner.py           # Validate JSONL against contract (DuckDB + Soda)
  attributor.py       # Registry-first blast radius + git blame chain
  schema_analyzer.py  # Diff two snapshots → BREAKING / COMPATIBLE
  ai_extensions.py    # Embedding drift, prompt validation, output violation rate
  report_generator.py # Aggregate all → JSON + PDF enforcer report
  create_violation.py # Inject test violations into data

contract_registry/
  subscriptions.yaml  # Downstream subscriber registry

generated_contracts/  # Date-stamped Bitol YAML + dbt YAML outputs
schema_snapshots/     # Per-contract timestamped snapshots + embedding baseline
validation_reports/   # Per-run validation JSON reports
violation_log/        # violations.jsonl — attributed violation log
enforcer_report/      # report_data.json + report_data.pdf
outputs/              # Source JSONL data (week2–week5)
```

## Validation modes

| Mode | Behaviour |
|---|---|
| `AUDIT` | Runs all checks, writes report, does not block |
| `WARN` | Prints warnings for violations, does not block |
| `ENFORCE` | Exits with code 1 on any failure — blocks the pipeline |

## Key contracts

| Contract ID | Data source | Registered subscribers |
|---|---|---|
| `week3-document-refinery-extractions` | `outputs/migrate/data/week3/extractions.jsonl` | `week4-cartographer` |
| `week4-cartographer-lineage` | `outputs/week4/lineage_snapshots.jsonl` | `week7-enforcer` |
| `week5-event-records` | `outputs/migrate/data/week5/events.jsonl` | `week7-enforcer` |
| `langsmith-traces` | `outputs/migrate/data/traces/runs.jsonl` | `week7-enforcer` |

## Dependencies

- [Bitol data contract standard v3.0.0](https://bitol.io)
- [DuckDB](https://duckdb.org) — in-process SQL validation
- [Soda Core](https://www.soda.io) — data quality checks (optional, falls back to DuckDB)
- [ydata-profiling](https://github.com/ydataai/ydata-profiling) — statistical schema inference
- [reportlab](https://www.reportlab.com) — PDF report generation
- [OpenRouter](https://openrouter.ai) — embedding drift via `openai/text-embedding-3-small`
