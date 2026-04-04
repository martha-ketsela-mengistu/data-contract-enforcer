"""
report_generator.py — Enforcer Report Generator

Aggregates all validation reports, violation logs, and AI extension results
into a single enforcer_report/report_data.json.

CLI:
    python contracts/report_generator.py \
      --output enforcer_report/report_data.json
"""

import argparse
import json
import os
import glob
import yaml
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
    _REPORTLAB = True
except ImportError:
    _REPORTLAB = False

logging.basicConfig(
    filename="report_generator.log",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

SEVERITY_DEDUCTIONS = {"CRITICAL": 20, "HIGH": 10, "MEDIUM": 5, "LOW": 1}
SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def load_all_reports(reports_dir: str = "validation_reports") -> List[Dict]:
    """Load all .json files from reports_dir, skipping malformed ones."""
    reports = []
    for path in glob.glob(os.path.join(reports_dir, "*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                reports.append(json.load(f))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Skipping malformed report {path}: {e}")
    logger.info(f"Loaded {len(reports)} validation reports from {reports_dir}")
    return reports


def load_violations_log(log_path: str = "violation_log/violations.jsonl") -> List[Dict]:
    violations = []
    if not os.path.exists(log_path):
        return violations
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    violations.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return violations


def load_ai_extensions(path: str = "validation_reports/ai_extensions.json") -> Optional[Dict]:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def load_registry(registry_path: str = "contract_registry/subscriptions.yaml") -> Dict:
    if not os.path.exists(registry_path):
        return {}
    with open(registry_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ---------------------------------------------------------------------------
# Health score
# ---------------------------------------------------------------------------

def compute_health_score(reports: List[Dict]) -> Tuple[int, List[Dict]]:
    """
    Start at 100, deduct per failure severity.
    Returns (clamped_score, all_fails_list).
    """
    score = 100
    all_fails = []
    for report in reports:
        for result in report.get("results", []):
            if result.get("status") in ("FAIL", "ERROR"):
                severity = result.get("severity", "LOW")
                score -= SEVERITY_DEDUCTIONS.get(severity, 1)
                all_fails.append(result)
    return max(0, min(100, score)), all_fails


# ---------------------------------------------------------------------------
# Plain-language explanation
# ---------------------------------------------------------------------------

def plain_language(result: Dict, registry_path: str = "contract_registry/subscriptions.yaml") -> str:
    """
    Convert a single failure result into a human-readable sentence.
    Looks up downstream subscribers from the registry.
    """
    registry = load_registry(registry_path)
    contract_id = result.get("check_id", "").split(".")[0]
    subs = [
        s["subscriber_id"]
        for s in registry.get("subscriptions", [])
        if s.get("contract_id") == contract_id
    ]
    sub_str = ", ".join(subs) if subs else "no registered subscribers"

    return (
        f"The '{result.get('column_name', 'unknown')}' field failed its "
        f"{result.get('check_type', 'unknown')} check. "
        f"Expected {result.get('expected', 'valid')}, found {result.get('actual_value', 'unknown')}. "
        f"Downstream subscribers affected: {sub_str}. "
        f"Records failing: {result.get('records_failing', 0)}."
    )


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------

def generate_report(
    reports_dir: str = "validation_reports",
    violations_log: str = "violation_log/violations.jsonl",
    ai_extensions_path: str = "validation_reports/ai_extensions.json",
    registry_path: str = "contract_registry/subscriptions.yaml",
    output_path: str = "enforcer_report/report_data.json",
) -> Dict[str, Any]:
    reports = load_all_reports(reports_dir)
    score, all_fails = compute_health_score(reports)

    now = datetime.now(timezone.utc)
    period_start = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    period_end = now.strftime("%Y-%m-%d")

    critical_count = sum(1 for f in all_fails if f.get("severity") == "CRITICAL")
    if score >= 90:
        health_narrative = f"Score {score}/100. All systems operating within contract parameters."
    else:
        health_narrative = f"Score {score}/100. {critical_count} critical issue(s) require immediate action."

    # Top violations — sort by severity then records_failing desc, deduplicate by (column_name, check_type)
    sorted_fails = sorted(
        all_fails,
        key=lambda f: (SEVERITY_ORDER.get(f.get("severity", "LOW"), 99), -f.get("records_failing", 0)),
    )
    seen_keys = set()
    deduped_fails = []
    for f in sorted_fails:
        key = (f.get("column_name", ""), f.get("check_type", ""))
        if key not in seen_keys:
            seen_keys.add(key)
            deduped_fails.append(f)
    top_violations = [plain_language(f, registry_path) for f in deduped_fails[:3]]

    violations_by_severity = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for f in all_fails:
        sev = f.get("severity", "LOW")
        if sev in violations_by_severity:
            violations_by_severity[sev] += 1

    # AI risk section
    ai = load_ai_extensions(ai_extensions_path)
    if ai:
        ai_risk = {
            "embedding_drift": ai.get("embedding_drift", {}).get("drift_score", "N/A"),
            "output_violation_rate": ai.get("output_violation_rate", {}).get("violation_rate", "N/A"),
            "status": ai.get("output_violation_rate", {}).get("status", "UNKNOWN"),
        }
    else:
        ai_risk = {
            "embedding_drift": "N/A",
            "output_violation_rate": "N/A",
            "status": "UNKNOWN",
        }

    # Recommendations — derived from actual failures, deduplicated
    seen_recs = set()
    recommendations = []
    for f in deduped_fails:
        col = f.get("column_name", "")
        ctype = f.get("check_type", "")
        if col and ctype == "range" and col not in seen_recs:
            seen_recs.add(col)
            recommendations.append(
                f"Update {col} in its producer to output values within the contracted range."
            )
    recommendations.append("Add contracts/runner.py as a required CI step before deployment.")
    recommendations.append("Schedule monthly baseline refresh for statistical drift thresholds.")
    recommendations = recommendations[:5]  # cap at 5

    report = {
        "report_date": now.strftime("%Y-%m-%d"),
        "generated_at": now.isoformat(),
        "period": f"{period_start} to {period_end}",
        "data_health_score": score,
        "health_narrative": health_narrative,
        "top_violations": top_violations,
        "violations_by_severity": violations_by_severity,
        "ai_risk": ai_risk,
        "recommendations": recommendations,
    }

    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    pdf_path = output_path.replace(".json", ".pdf")
    _write_pdf(report, pdf_path)

    print(f"Enforcer Report generated: {output_path}")
    print(f"  Health score: {score}/100")
    print(f"  {health_narrative}")
    print(f"  Top violations: {len(top_violations)}")
    logger.info(f"Enforcer report written to {output_path}, score={score}")
    return report


def _write_pdf(report: Dict[str, Any], pdf_path: str) -> None:
    if not _REPORTLAB:
        logger.warning("reportlab not installed — skipping PDF output")
        print("  PDF skipped: install reportlab to enable PDF output")
        return

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("Title", parent=styles["Title"], fontSize=18, spaceAfter=6)
    h2_style = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=13, spaceBefore=12, spaceAfter=4)
    body_style = styles["BodyText"]
    bullet_style = ParagraphStyle("Bullet", parent=styles["BodyText"], leftIndent=14, spaceAfter=2)

    score = report.get("data_health_score", 0)
    score_color = colors.green if score >= 80 else (colors.orange if score >= 50 else colors.red)
    score_style = ParagraphStyle(
        "Score", parent=styles["BodyText"], fontSize=28, textColor=score_color, spaceAfter=6
    )

    doc = SimpleDocTemplate(
        pdf_path, pagesize=A4,
        leftMargin=2 * cm, rightMargin=2 * cm,
        topMargin=2 * cm, bottomMargin=2 * cm,
    )
    story = []

    story.append(Paragraph("Enforcer Report", title_style))
    story.append(Paragraph(
        f"Report Date: {report.get('report_date', 'N/A')} &nbsp;|&nbsp; Period: {report.get('period', 'N/A')}",
        body_style,
    ))
    story.append(Spacer(1, 0.3 * cm))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.grey))
    story.append(Spacer(1, 0.4 * cm))

    story.append(Paragraph("Data Health Score", h2_style))
    story.append(Paragraph(f"{score}/100", score_style))
    story.append(Paragraph(report.get("health_narrative", ""), body_style))
    story.append(Spacer(1, 0.3 * cm))

    story.append(Paragraph("Violations by Severity", h2_style))
    vbs = report.get("violations_by_severity", {})
    sev_data = [["Severity", "Count"]] + [[k, str(v)] for k, v in vbs.items()]
    sev_table = Table(sev_data, colWidths=[6 * cm, 3 * cm])
    sev_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#333333")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#f5f5f5"), colors.white]),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(sev_table)
    story.append(Spacer(1, 0.3 * cm))

    top_v = report.get("top_violations", [])
    if top_v:
        story.append(Paragraph("Top Violations", h2_style))
        for v in top_v:
            story.append(Paragraph(f"• {v}", bullet_style))
        story.append(Spacer(1, 0.3 * cm))

    ai = report.get("ai_risk", {})
    story.append(Paragraph("AI Risk", h2_style))
    ai_data = [
        ["Metric", "Value"],
        ["Embedding Drift", str(ai.get("embedding_drift", "N/A"))],
        ["Output Violation Rate", str(ai.get("output_violation_rate", "N/A"))],
        ["Status", str(ai.get("status", "UNKNOWN"))],
    ]
    ai_table = Table(ai_data, colWidths=[7 * cm, 6 * cm])
    ai_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#333333")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#f5f5f5"), colors.white]),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(ai_table)
    story.append(Spacer(1, 0.3 * cm))

    recs = report.get("recommendations", [])
    if recs:
        story.append(Paragraph("Recommendations", h2_style))
        for r in recs:
            story.append(Paragraph(f"• {r}", bullet_style))

    doc.build(story)
    print(f"  PDF report generated: {pdf_path}")
    logger.info(f"PDF report written to {pdf_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enforcer Report Generator")
    parser.add_argument("--output", default="enforcer_report/report_data.json",
                        help="Output path for report_data.json")
    parser.add_argument("--reports-dir", default="validation_reports",
                        help="Directory containing validation report JSON files")
    parser.add_argument("--violations-log", default="violation_log/violations.jsonl",
                        help="Path to violations JSONL log")
    parser.add_argument("--ai-extensions", default="validation_reports/ai_extensions.json",
                        help="Path to ai_extensions.json")
    parser.add_argument("--registry", default="contract_registry/subscriptions.yaml",
                        help="Path to subscriptions.yaml")
    args = parser.parse_args()

    generate_report(
        reports_dir=args.reports_dir,
        violations_log=args.violations_log,
        ai_extensions_path=args.ai_extensions,
        registry_path=args.registry,
        output_path=args.output,
    )
