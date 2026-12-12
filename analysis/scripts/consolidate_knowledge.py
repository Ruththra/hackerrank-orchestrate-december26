#!/usr/bin/env python3
"""Consolidate release-backed analytical references. Verification runs in a scratch checkout."""

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ANALYSIS = ROOT / "analysis"
OUTPUT = ANALYSIS / "outputs/dataset_knowledge.json"
PHASES = (
    "dataset_inventory", "database_schema", "data_quality", "data_relationships", "business_metrics",
    "creative_analysis", "worked_examples", "campaign_analysis", "edge_cases",
)
CONTRACTS = ("AGENTS.md", "README.md", "problem_statement.md", "SUBMISSION.md", "dataset/output_json.md")
DOCS = ("analysis/reports/10_dataset_knowledge.md", "docs/IMPLEMENTATION_SPEC.md", "docs/VALIDATION_SPEC.md")
HEADER = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)
RULES = {
    "ab_tests": "Join to each member delivery; key each arm by comparison_id and arm_id. Apply reported_on before reconstructing both arms.",
    "ad_limits": "Resolve exact scope_id and ad_id. Filter reported_on by cutoff and effective_on by authorized horizon before precedence.",
    "ads": "Resolve ad_id and assert campaign_id and source. Split media_path on newlines in order. Do not collapse variants sharing bytes.",
    "case_scopes": "Join request case_id to scopes. Enforce eligible = 1 for funding. Keep excluded scopes for diagnostics and detached peers for context.",
    "delivery_report": "Join scope_id and ad_id to the original owned placement. Include delivery_date through cutoff; count spend once per delivery_id.",
    "outcome_reports": "Select exact request success_event and stage outcome as of cutoff per delivery. Preserve revisions, definition and pending settlement.",
    "secondary_reports": "Select exact secondary_metric as of cutoff per delivery. Carry numerator, denominator, window and settlement separately.",
    "video_segment_metrics": "Join via delivery_id and cutoff. Offsets are from the original master; keep multiple segments separate.",
}
UNRESOLVED = {
    "hosted_csv_header": "The local contract has four names different from the Phase 00 live overview. Hosted validator behavior remains unverified.",
    "rubric": "Challenge-specific grading weights, thresholds and hidden cases were not established.",
    "limit_horizon": "A decision deadline is not necessarily rollout start. Generic capacity units, cap scope, expiry, and equal-precedence conflicting records require explicit evidence.",
    "projection_and_precision": "No universal response curve, denominator scaling, rounding rule, full-spend target, optimization tie-break or portfolio constraint is documented.",
    "cohort_semantics": "Compatibility, attribution and causal isolation can remain unproven even with a complete join. Measurement notes and assignment audits govern.",
    "media": "Spoken wording, unreadable fine print, uninspected frames, actual click destination and some served intervals are unresolved. A small report-duration mismatch has no established cause.",
    "runtime_and_security": "Provider, model, quotas, cost and behavior under adversarial content remain to be tested; a static text screen cannot establish safety.",
    "evaluation": "Pair differences and scoped witness calculations do not provide complete scored expected answers or establish evaluator accuracy.",
}
RECONCILIATIONS = (
    ("Inventory naming", "Catalog ownership resolves the ten media-only folder slugs as peer contexts; the seven Fanout ads are attachment-free. All 88 catalog paths resolve."),
    ("Spend fan-out", "There are 2,155 delivery rows, including 45 detached peer deliveries. Safe cutoff-visible campaign ownership yields 2,110 rows. The exact-label wide join and the all-label wide join inflate spend by different amounts."),
    ("Precision and order", "All 270 worked metric rows match half-even display. Half-up changes ten displays; the guide supplies no universal rounding rule. Case 01 differs in sequence only, with identical allocation triples."),
    ("Eligibility and timing", "Published future-effective limit rows appear in 68 cases, all after the corresponding decision deadline. Cutoff and deadline selection coincide here; publication and rollout applicability remain independent."),
    ("Missing status", "A measured zero is numeric; a pending snapshot remains null. An explicitly supported bounded authorization check can still resolve a decision without converting the report to confirmed."),
    ("Scored patterns", "There are 14 exclusive positive-count scored pattern buckets. A sample-only market-split bucket and nonexclusive capabilities are separate analytical axes."),
)
PIPELINE = (
    "Read the request, brief, placements and exact metric labels. Interpret explicit override or additional terms with provenance.",
    "Build a cutoff-limited source packet with ownership, dates, selected revisions and no child join fan-out.",
    "Check eligibility, units, windows, pending values and compatible cohort aggregation before computing the benefits and secondary rates.",
    "Check current signed eligibility and capacity, spending ceilings, option compatibility and relevant creative approval.",
    "Choose a supported feasible rollout, including partial or no spend. Apply explicit local, pooled and worst-case constraints at their stated grain.",
    "Analyze completed comparisons and price any proposed test against the residual, respecting eligible enrollment and review timing.",
    "Validate schema, budget, provenance, factual support, requested fields and cutoff before serialization.",
)
RUNTIME_REUSE = {
    "safe_candidate_components": ["Read-only joins adapted to the production data path", "Schema and formula reference",
                                  "Content-hash-pinned asset metadata and factual asset observations derived from supplied media"],
    "rebuild_or_project_narrowly": ["Release-backed media cache populated locally; keep asset, ad and served interval identity separate",
                                  "Brief and case evidence packet from original inputs with runtime cutoff filters"],
    "analysis_or_validation_only": ["Worked answers", "Paired-case and synthetic fixtures", "Case-specific review notes and reconstructed decisions",
                                    "Whole-dataset snapshots and future evidence", "Full analytical JSON bundles and caches in submission archives"],
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(stem):
    return json.loads((ANALYSIS / "outputs" / f"{stem}.json").read_text(encoding="utf-8"))


def verify_rebuild():
    """Keep prior artifacts intact while executing all upstream generators in dependency order."""
    with tempfile.TemporaryDirectory(prefix="orchestrate-knowledge-") as name:
        scratch = Path(name)
        shutil.copytree(ROOT / "dataset", scratch / "dataset")
        for folder in ("scripts", "reports"):
            shutil.copytree(ANALYSIS / folder, scratch / "analysis" / folder,
                            ignore=shutil.ignore_patterns("__pycache__"))
        (scratch / "analysis/outputs").mkdir()
        for file in CONTRACTS:
            if not file.startswith("dataset/"):
                shutil.copy2(ROOT / file, scratch / file)
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        for stem in PHASES:
            subprocess.run([sys.executable, f"analysis/scripts/{stem}.py"], cwd=scratch, env=env, check=True)
            path = Path(f"analysis/outputs/{stem}.json")
            if digest(scratch / path) != digest(ROOT / path):
                raise ValueError(f"{path} differs after clean reproduction")
            print(f"Verified {path} byte-for-byte", flush=True)


def read_headers(expected):
    for name, rows in (("output.csv", 0), ("sample_output.csv", 37)):
        with (ROOT / "dataset" / name).open(encoding="utf-8", newline="") as source:
            reader = csv.reader(source)
            assert tuple(next(reader)) == expected
            assert sum(1 for _ in reader) == rows


def consolidate():
    source = {name: load(name) for name in PHASES}
    original = source["dataset_inventory"]
    schema = source["database_schema"]
    quality = source["data_quality"]
    joins = source["data_relationships"]
    formulas = source["business_metrics"]
    creative = source["creative_analysis"]
    worked = source["worked_examples"]
    campaigns = source["campaign_analysis"]
    edge = source["edge_cases"]

    files = {r["path"]: r["sha256"] for r in original["files"]}
    assert len(files) == original["file_count"] == 131
    assert set(files) == {p.relative_to(ROOT).as_posix() for p in (ROOT / "dataset").rglob("*") if p.is_file()}
    for filename, expected in files.items():
        assert digest(ROOT / filename) == expected, filename
    assert files == quality["source_sha256"]
    for dependent in (campaigns, edge):
        for filename, expected in dependent["reviewed_artifact_sha256"].items():
            assert digest(ROOT / filename) == expected, filename
    read_headers(HEADER)
    assert tuple(worked["schema"]["csv_columns"]) == HEADER
    assert set(campaigns["cases"]) == set(joins["coverage"]) == set(formulas["cases"]) == set(creative["cases"])
    assert len(campaigns["cases"]) == 537 and len(campaigns["campaigns"]) == 30
    distribution = campaigns["distribution"]["decision_pattern"]["scored"]
    assert len(distribution) == 14 and sum(distribution.values()) == 500
    assert len(formulas["formula_reference"]) == 18 and len(joins["relationships"]) == 27
    assert worked["summary"]["worked_cases"] == 37 and worked["summary"]["metric_rows_with_mismatches"] == 0
    assert edge["summary"]["scored_pairs_rechecked"] == len(campaigns["pairs"]["scored"]) == 225
    assert len(edge["failure_mode_register"]) == 21 and edge["summary"]["executed_fixture_assertions"] == 218
    report_paths = sorted((ANALYSIS / "reports").glob("0[0-9]_*.md"))
    assert len(report_paths) == 10
    sources = [*report_paths, *(ROOT / name for name in (*CONTRACTS, *DOCS)),
               *(ANALYSIS / "scripts" / f"{name}.py" for name in PHASES),
               *(ANALYSIS / "outputs" / f"{name}.json" for name in PHASES)]
    return {
        "version": 1,
        "audience": "Development reference. Runtime should derive case evidence from the supplied release.",
        "readiness": "PASS for production development; hosted acceptance, runtime and scored evaluation remain open.",
        "status_legend": {"requirements": "Published or release contract", "empirical": "Observed and replayed",
                          "proposed": "Architecture or safeguard to implement", "unresolved": "Insufficient evidence"},
        "provenance_sha256": {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(sources)},
        "release": {"source_file_count": len(files), "source_sha256": files, "scored_cases": 500, "samples": 37,
                    "quality_findings": len(quality["findings"]), "catalog_summary": creative["summary"]},
        "database_reference": {
            name: {"database": db["path"], "objects": db["objects"], "retrieval_rule": RULES[name],
                   **{field: table[field] for field in ("columns", "primary_key", "foreign_keys", "indexes", "row_count")}}
            for db in schema["databases"] for name, table in db["tables"].items()
        },
        "join_reference": {
            name: {k: record[k] for k in ("left_table", "left_key", "right_table", "right_key", "cardinality",
                                          "declared_foreign_key", "joined_rows") if k in record}
            for name, record in joins["relationships"].items()
        },
        "version_reference": joins["versions"],
        "cutoff_sql_reference": {"artifact": "analysis/outputs/data_relationships.json", "key": "sql_execution"},
        "metric_formulas": formulas["formula_reference"],
        "campaign_profiles": campaigns["campaigns"],
        "scored_primary_patterns": distribution,
        "capability_reference": {k: {**{field: v[field] for field in ("responsibility", "scope", "scored_coverage_pct")},
                                     "scored_count": len(v["scored_case_ids"]), "sample_count": len(v["sample_case_ids"])}
                                 for k, v in campaigns["scenario_coverage"]["capabilities"].items()},
        "decision_sequence": PIPELINE,
        "output_contract": {"reference": "dataset/output_json.md", **worked["schema"]},
        "reconciliations": dict(RECONCILIATIONS),
        "unresolved": UNRESOLVED,
        "runtime_reuse": RUNTIME_REUSE,
        "validation": {"verified_counts": edge["summary"], "worked_results": worked["summary"],
                       "failure_modes": edge["failure_mode_register"],
                       "fixture_reference": "analysis/outputs/edge_cases.json",
                       "worked_reference": "analysis/outputs/worked_examples.json",
                       "paired_reference": "analysis/outputs/campaign_analysis.json",
                       "fanout_cents": edge["release_invariants"]["fanout"]},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-rebuild", action="store_true",
                        help="Regenerate and compare all nine prior JSON artifacts in a scratch checkout.")
    args = parser.parse_args()
    if args.verify_rebuild:
        verify_rebuild()
    result = consolidate()
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT.relative_to(ROOT)} and verified all 131 release file hashes.")


if __name__ == "__main__":
    main()
