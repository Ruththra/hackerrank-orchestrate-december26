"""Audit release relationships and run cutoff-aware retrieval examples."""

import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from data_quality import KEYS, group, read_csv, requests_and_briefs


ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset"
OUTPUT = ROOT / "analysis/outputs/data_relationships.json"

VISIBLE = """
WITH visible_delivery AS (
    SELECT q.case_id, q.as_of, q.success_event, q.secondary_metric,
           s.eligible, s.max_spend_usd AS scope_cap_usd,
           d.scope_id, d.delivery_id, d.delivery_date, d.ad_id,
           CAST(ROUND(d.spend_usd * 100) AS INTEGER) AS spend_cents
    FROM requests q
    JOIN case_scopes.case_scopes s ON s.case_id = q.case_id
    JOIN delivery_report.delivery_report d ON d.scope_id = s.scope_id
    JOIN ads.ads a ON a.ad_id = d.ad_id AND a.campaign_id = q.campaign_id
                  AND a.ad_source = 'campaign'
    WHERE d.delivery_date <= q.as_of
)
"""

SAFE = VISIBLE + """,
primary_ranked AS (
    SELECT d.case_id, d.delivery_id, o.report_id, o.count, o.reported_on, o.settles_on,
           o.measurement_definition,
           ROW_NUMBER() OVER (PARTITION BY d.case_id, d.delivery_id ORDER BY o.reported_on DESC) AS seq
    FROM visible_delivery d
    JOIN outcome_reports.outcome_reports o ON o.delivery_id = d.delivery_id
      AND o.event = d.success_event AND o.stage = 'outcome' AND o.reported_on <= d.as_of
),
secondary_ranked AS (
    SELECT d.case_id, d.delivery_id, r.report_id, r.numerator, r.denominator,
           r.window_days, r.reported_on, r.settles_on,
           ROW_NUMBER() OVER (PARTITION BY d.case_id, d.delivery_id ORDER BY r.reported_on DESC) AS seq
    FROM visible_delivery d
    JOIN secondary_reports.secondary_reports r ON r.delivery_id = d.delivery_id
      AND r.metric = d.secondary_metric AND r.reported_on <= d.as_of
)
SELECT d.*, p.report_id AS outcome_id, p.count AS outcomes, p.reported_on AS outcome_reported_on,
       p.settles_on AS outcome_settles_on, p.measurement_definition,
       r.report_id AS secondary_id, r.numerator, r.denominator,
       r.window_days, r.reported_on AS secondary_reported_on, r.settles_on AS secondary_settles_on
FROM visible_delivery d
LEFT JOIN primary_ranked p ON p.case_id = d.case_id AND p.delivery_id = d.delivery_id AND p.seq = 1
LEFT JOIN secondary_ranked r ON r.case_id = d.case_id AND r.delivery_id = d.delivery_id AND r.seq = 1
ORDER BY d.case_id, d.delivery_id
"""

METRIC_JOIN = """
LEFT JOIN outcome_reports.outcome_reports o ON o.delivery_id = d.delivery_id
 AND o.reported_on <= d.as_of {outcome_filter}
LEFT JOIN secondary_reports.secondary_reports r ON r.delivery_id = d.delivery_id
 AND r.reported_on <= d.as_of {secondary_filter}
"""

FANOUT_TOTALS = """
SELECT d.case_id, COUNT(*) AS joined_rows,
       COUNT(DISTINCT d.delivery_id) AS distinct_deliveries,
       SUM(d.spend_cents) AS spend_cents,
       SUM(CASE WHEN o.stage = 'outcome' AND o.event = d.success_event THEN o.count END) AS outcomes,
       SUM(CASE WHEN r.metric = d.secondary_metric AND r.numerator IS NOT NULL
           AND r.denominator > 0 THEN r.numerator END) AS numerator,
       SUM(CASE WHEN r.metric = d.secondary_metric AND r.numerator IS NOT NULL
           AND r.denominator > 0 THEN r.denominator END) AS denominator
FROM visible_delivery d
"""

RAW_EXACT = VISIBLE + FANOUT_TOTALS + METRIC_JOIN.format(
    outcome_filter="AND o.stage = 'outcome' AND o.event = d.success_event",
    secondary_filter="AND r.metric = d.secondary_metric",
) + " GROUP BY d.case_id ORDER BY d.case_id"
RAW_ALL = VISIBLE + FANOUT_TOTALS + METRIC_JOIN.format(outcome_filter="", secondary_filter="") + """
LEFT JOIN ad_limits.ad_limits l ON l.scope_id = d.scope_id AND l.ad_id = d.ad_id
 AND l.reported_on <= d.as_of
LEFT JOIN ab_tests.ab_tests e ON e.delivery_id = d.delivery_id AND e.reported_on <= d.as_of
LEFT JOIN video_segment_metrics.video_segment_metrics v ON v.delivery_id = d.delivery_id
 AND v.reported_on <= d.as_of
GROUP BY d.case_id ORDER BY d.case_id
"""

LIMIT_VERSIONS = """
SELECT q.case_id, q.as_of, q.decision_deadline, l.*
FROM requests q
JOIN case_scopes.case_scopes s ON s.case_id = q.case_id AND s.eligible = 1
JOIN ad_limits.ad_limits l ON l.scope_id = s.scope_id AND l.reported_on <= q.as_of
JOIN ads.ads a ON a.ad_id = l.ad_id AND a.campaign_id = q.campaign_id AND a.ad_source = 'campaign'
ORDER BY q.case_id, l.scope_id, l.ad_id, l.effective_on, l.reported_on, l.limit_id
"""

LIMIT_AT_HORIZON = """
WITH ordered AS (
    SELECT l.*,
           DENSE_RANK() OVER (PARTITION BY l.scope_id, l.ad_id
              ORDER BY l.effective_on DESC, l.reported_on DESC) AS precedence
    FROM requests q
    JOIN case_scopes.case_scopes s ON s.case_id = q.case_id AND s.eligible = 1
    JOIN ad_limits.ad_limits l ON l.scope_id = s.scope_id
      AND l.reported_on <= q.as_of AND l.effective_on <= :rollout_date
    JOIN ads.ads a ON a.ad_id = l.ad_id AND a.campaign_id = q.campaign_id AND a.ad_source = 'campaign'
    WHERE q.case_id = :case_id
)
SELECT * FROM ordered WHERE precedence = 1 ORDER BY scope_id, ad_id, limit_id
"""

COMPARISON = VISIBLE + """
SELECT d.case_id, t.comparison_id, t.arm_id, d.delivery_id, d.scope_id,
       d.ad_id, t.reported_on, t.assignment_method, t.changed_element, t.held_fixed
FROM visible_delivery d
JOIN ab_tests.ab_tests t ON t.delivery_id = d.delivery_id AND t.reported_on <= d.as_of
ORDER BY d.case_id, t.comparison_id, t.arm_id, d.delivery_id
"""

VIDEO = VISIBLE + """
SELECT d.case_id, v.*
FROM visible_delivery d
JOIN video_segment_metrics.video_segment_metrics v
 ON v.delivery_id = d.delivery_id AND v.reported_on <= d.as_of
ORDER BY d.case_id, v.delivery_id, v.segment_start_ms, v.segment_report_id
"""

PEER_BASE = """
SELECT q.case_id, p.delivery_id, p.scope_id, p.ad_id, p.delivery_date, a.brand
FROM requests q
JOIN ads.ads a ON a.campaign_id = q.campaign_id AND a.ad_source = 'peer'
JOIN delivery_report.delivery_report p ON p.ad_id = a.ad_id AND p.delivery_date <= q.as_of
JOIN case_scopes.case_scopes s ON s.scope_id = p.scope_id AND s.case_id IS NULL
"""
PEERS = PEER_BASE + " ORDER BY q.case_id, p.delivery_id"
PEER_REPORTS = "WITH visible_peers AS (" + PEER_BASE + """)
SELECT p.case_id, p.delivery_id, 'outcome_reports' AS family, r.report_id, r.event AS label, r.reported_on
FROM visible_peers p JOIN requests q ON q.case_id = p.case_id
JOIN outcome_reports.outcome_reports r ON r.delivery_id = p.delivery_id AND r.reported_on <= q.as_of
UNION ALL
SELECT p.case_id, p.delivery_id, 'secondary_reports', r.report_id, r.metric, r.reported_on
FROM visible_peers p JOIN requests q ON q.case_id = p.case_id
JOIN secondary_reports.secondary_reports r ON r.delivery_id = p.delivery_id AND r.reported_on <= q.as_of
ORDER BY 1, 2, 3, 4
"""

OWNERSHIP = {
    "delivery": """
        SELECT d.delivery_id, d.delivery_date, d.ad_id, s.case_id, a.campaign_id, a.ad_source, s.eligible,
               CASE WHEN s.scope_id IS NULL OR a.ad_id IS NULL THEN 'broken_reference'
                    WHEN s.case_id IS NULL AND a.ad_source = 'peer' THEN 'detached_peer'
                    WHEN s.case_id IS NOT NULL AND a.ad_source = 'campaign'
                         AND q.campaign_id = a.campaign_id THEN 'case_campaign'
                    ELSE 'source_or_ownership_mismatch' END AS classification
        FROM delivery_report.delivery_report d
        LEFT JOIN case_scopes.case_scopes s ON s.scope_id = d.scope_id
        LEFT JOIN ads.ads a ON a.ad_id = d.ad_id
        LEFT JOIN requests q ON q.case_id = s.case_id ORDER BY d.delivery_id""",
    "limits": """
        SELECT l.limit_id, s.case_id, l.scope_id, l.ad_id, s.eligible,
               q.campaign_id AS request_campaign, a.campaign_id AS ad_campaign, a.ad_source,
               EXISTS (SELECT 1 FROM delivery_report.delivery_report d
                       WHERE d.scope_id = l.scope_id AND d.ad_id = l.ad_id) AS pair_has_delivery
        FROM ad_limits.ad_limits l
        LEFT JOIN case_scopes.case_scopes s ON s.scope_id = l.scope_id
        LEFT JOIN ads.ads a ON a.ad_id = l.ad_id
        LEFT JOIN requests q ON q.case_id = s.case_id ORDER BY l.limit_id""",
    "comparisons": """
        SELECT t.comparison_id, t.arm_id, t.delivery_id, q.case_id,
               q.campaign_id AS request_campaign, a.campaign_id AS ad_campaign, a.ad_source
        FROM ab_tests.ab_tests t
        LEFT JOIN delivery_report.delivery_report d ON d.delivery_id = t.delivery_id
        LEFT JOIN case_scopes.case_scopes s ON s.scope_id = d.scope_id
        LEFT JOIN requests q ON q.case_id = s.case_id
        LEFT JOIN ads.ads a ON a.ad_id = d.ad_id
        ORDER BY t.comparison_id, t.arm_id, t.delivery_id""",
}

WEAK_KEYS = {
    "scope_only_limit_join": """
        SELECT s.case_id, COUNT(*) AS wrong_pairs
        FROM delivery_report.delivery_report d
        JOIN ad_limits.ad_limits l ON l.scope_id = d.scope_id AND l.ad_id <> d.ad_id
        JOIN case_scopes.case_scopes s ON s.scope_id = d.scope_id
        GROUP BY s.case_id ORDER BY s.case_id""",
    "arm_only_comparison_join": """
        SELECT a.arm_id, COUNT(*) AS wrong_pairs
        FROM ab_tests.ab_tests a JOIN ab_tests.ab_tests b
          ON b.arm_id = a.arm_id AND b.comparison_id <> a.comparison_id
        GROUP BY a.arm_id ORDER BY a.arm_id""",
}

EDGES = (
    ("brief_requests", "briefs", "requests", "campaign_id", "campaign_id"),
    ("sample_worked", "sample_requests", "worked", "case_id", "case_id"),
    ("request_scopes", "requests", "case_scopes", "case_id", "case_id"),
    ("brief_ads", "briefs", "ads", "campaign_id", "campaign_id"),
    ("request_ads_by_campaign", "requests", "ads", "campaign_id", "campaign_id"),
    ("scope_deliveries", "case_scopes", "delivery_report", "scope_id", "scope_id"),
    ("ad_deliveries", "ads", "delivery_report", "ad_id", "ad_id"),
    ("delivery_outcomes", "delivery_report", "outcome_reports", "delivery_id", "delivery_id"),
    ("delivery_secondary", "delivery_report", "secondary_reports", "delivery_id", "delivery_id"),
    ("scope_limits", "case_scopes", "ad_limits", "scope_id", "scope_id"),
    ("ad_limits", "ads", "ad_limits", "ad_id", "ad_id"),
    ("delivery_limit_pair", "delivery_report", "ad_limits", "scope_id ad_id", "scope_id ad_id"),
    ("delivery_comparison_membership", "delivery_report", "ab_tests", "delivery_id", "delivery_id"),
    ("comparison_memberships", "comparisons", "ab_tests", "comparison_id", "comparison_id"),
    ("comparison_arm_memberships", "arms", "ab_tests", "comparison_id arm_id", "comparison_id arm_id"),
    ("request_comparisons", "requests", "comparison_cases", "case_id", "case_id"),
    ("worked_metric_delivery_pair", "delivery_pairs", "worked_metrics", "scope_id ad_id", "scope_id ad_id"),
    ("delivery_video", "delivery_report", "video_segment_metrics", "delivery_id", "delivery_id"),
    ("outcomes_secondary_on_delivery", "outcome_reports", "secondary_reports", "delivery_id", "delivery_id"),
    ("ad_media", "ads", "media_links", "ad_id", "ad_id"),
    ("media_ads", "media_files", "media_links", "path", "path"),
    ("worked_allocation_scope", "case_scopes", "worked_allocations", "scope_id", "scope_id"),
    ("worked_allocation_ad", "ads", "worked_allocations", "ad_id", "ad_id"),
    ("worked_metric_scope", "case_scopes", "worked_metrics", "scope_id", "scope_id"),
    ("worked_metric_ad", "ads", "worked_metrics", "ad_id", "ad_id"),
    ("worked_creative_ad", "ads", "worked_creatives", "ad_id", "ad_id"),
    ("worked_comparison_arm", "arms", "worked_arms", "comparison_id arm_id", "comparison_id arm_id"),
)


def bootstrap(db):
    requests, briefs, facts, _ = requests_and_briefs()
    for table in KEYS:
        uri = (DATASET / f"{table}.sqlite").resolve().as_uri() + "?mode=ro"
        db.execute(f"ATTACH DATABASE ? AS {table}", (uri,))
    db.execute("""CREATE TABLE requests (
        case_id TEXT PRIMARY KEY, campaign_id TEXT, as_of TEXT, decision_deadline TEXT,
        success_event TEXT, secondary_metric TEXT, subset TEXT)""")
    fields = ("case_id", "campaign_id", "as_of", "decision_deadline", "success_event", "secondary_metric")
    db.executemany("INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?)", [
        (*[r[f] for f in fields], facts[case]["subset"]) for case, r in sorted(requests.items())
    ])
    db.execute("PRAGMA query_only = ON")
    return requests, briefs, facts


def audit_query(db, queries, name, sql, params=None):
    rows = [dict(row) for row in db.execute(sql, params or {})]
    queries.setdefault(name, {"sql": sql.strip(), "runs": []})
    queries[name]["runs"].append({"parameters": params or {}, "row_count": len(rows)})
    return rows


def relationship(left, right, left_key, right_key):
    left_groups = group(left, *left_key.split())
    right_groups = group(right, *right_key.split())
    shared = {key for key in left_groups.keys() & right_groups.keys() if None not in key}
    pairs = Counter((len(left_groups[k]), len(right_groups[k])) for k in shared)
    left_max = max((a for a, _ in pairs), default=0)
    right_max = max((b for _, b in pairs), default=0)

    def profile(groups, other):
        unmatched = [key for key in groups.keys() - shared if None not in key]
        counts = Counter({0: sum(len(groups[key]) for key in unmatched)})
        for key in shared:
            counts[len(other[key])] += len(groups[key])
        return {
            "rows": sum(map(len, groups.values())),
            "null_key_rows": sum(len(value) for key, value in groups.items() if None in key),
            "non_null_unmatched_rows": counts[0],
            "non_null_unmatched_keys": sorted(unmatched),
            "matches_per_row_histogram_excluding_null_keys": dict(counts),
        }

    return {
        "cardinality": f"{'N' if left_max > 1 else left_max}:{'N' if right_max > 1 else right_max}",
        "matched_keys": len(shared),
        "joined_rows": sum(a * b * n for (a, b), n in pairs.items()),
        "per_key_degree_histogram": {f"{a}:{b}": n for (a, b), n in sorted(pairs.items())},
        "left": profile(left_groups, right_groups),
        "right": profile(right_groups, left_groups),
    }


def file_edges(tables, requests, briefs, facts):
    _, worked = read_csv("sample_output.csv")
    tables.update(
        briefs=[{"campaign_id": case, **brief} for case, brief in sorted(briefs.items())],
        requests=list(requests.values()),
        sample_requests=[row for case, row in requests.items() if facts[case]["subset"] == "sample"],
        worked=worked,
    )
    tables["media_files"] = [
        {"path": path.relative_to(DATASET).as_posix()}
        for path in sorted((DATASET / "media").rglob("*")) if path.is_file()
    ]
    tables["media_links"] = [
        {"ad_id": ad["ad_id"], "path": path, "position": position}
        for ad in tables["ads"] for position, path in enumerate(ad["media_path"].splitlines(), 1)
    ]
    for alias, keys in (
        ("comparisons", ("comparison_id",)), ("arms", ("comparison_id", "arm_id")),
    ):
        tables[alias] = [
            dict(zip(keys, key)) for key in sorted(group(tables["ab_tests"], *keys))
        ]
    tables["worked_allocations"], tables["worked_metrics"], tables["worked_arms"] = [], [], []
    tables["worked_creatives"] = []
    for row in worked:
        case = row["case_id"]
        for col, alias in (("allocations_json", "worked_allocations"), ("decision_metrics_json", "worked_metrics")):
            tables[alias].extend(
                {"case_id": case, "scope_id": item["scope"]["scope_id"],
                 "ad_id": item["ad_variant_id"], **item}
                for item in json.loads(row[col])
            )
        for item in json.loads(row["comparisons_json"]):
            if item["status"] == "analyzed":
                tables["worked_arms"].extend(
                    {"case_id": case, "comparison_id": item["comparison_id"], "arm_id": arm_id}
                    for arm_id in item["arms"]
                )
        tables["worked_creatives"].extend(
            {"case_id": case, "ad_id": item.get("ad_variant_id"), "source_id": item.get("source_id")}
            for item in json.loads(row["creative_recommendations_json"])
        )


def matrix(tables):
    return {
        name: {"left_table": left, "right_table": right, "left_key": lk.split(),
               "right_key": rk.split(), "declared_foreign_key": False,
               **relationship(tables[left], tables[right], lk, rk)}
        for name, left, right, lk, rk in EDGES
    }


def snapshot_versions(tables):
    output = {}
    for table, key, identity, chronology in (
        ("outcome_reports", ("delivery_id", "event"), "report_id", ("reported_on",)),
        ("secondary_reports", ("delivery_id", "metric"), "report_id", ("reported_on",)),
        ("ad_limits", ("scope_id", "ad_id"), "limit_id", ("effective_on", "reported_on")),
    ):
        families = group(tables[table], *key)
        rows = [
            {"key": family, "versions": [
                {c: r[c] for c in (identity, *chronology)}
                for r in sorted(members, key=lambda r: tuple(r[c] for c in (*chronology, identity)))
            ]} for family, members in sorted(families.items()) if len(members) > 1
        ]
        output[table] = {
            "identity_key": identity, "series_key": key, "ordering_fields": chronology,
            "series_count": len(families), "series_size_histogram": dict(Counter(map(len, families.values()))),
            "repeated_series": rows,
            "chronology_ties": [key for key, records in group(tables[table], *key, *chronology).items()
                                if len(records) > 1],
        }
    return output


def ownership_results(ownership, tables, relationships):
    delivered_cases = {row["delivery_id"]: row["case_id"] for row in ownership["delivery"]}
    scopes = {row["scope_id"]: row for row in tables["case_scopes"]}
    cases_by_ad = defaultdict(set)
    for row in tables["delivery_report"]:
        case = delivered_cases[row["delivery_id"]]
        if case:
            cases_by_ad[row["ad_id"]].add(case)
    campaigns = group(tables["requests"], "campaign_id")
    for row in tables["ads"]:
        if row["ad_source"] == "peer":
            cases_by_ad[row["ad_id"]].update(r["case_id"] for r in campaigns[(row["campaign_id"],)])
    test_rows = ownership["comparisons"]
    case_count = {cid: len({r["case_id"] for r in rs})
                  for (cid,), rs in group(test_rows, "comparison_id").items()}
    source_errors = [
        r for r in test_rows if not r["case_id"] or r["ad_source"] != "campaign"
        or r["request_campaign"] != r["ad_campaign"]
    ]
    optional_unmatched = {
        edge: relationships[edge]["left"]["non_null_unmatched_keys"]
        for edge in ("scope_deliveries", "delivery_secondary", "delivery_comparison_membership",
                     "delivery_video", "scope_limits", "ad_limits", "ad_media")
    }
    return {
        "delivery_categories": dict(Counter(r["classification"] for r in ownership["delivery"])),
        "delivery_mismatches": [r for r in ownership["delivery"]
                                if r["classification"] not in {"case_campaign", "detached_peer"}],
        "limit_mismatches": [r for r in ownership["limits"] if r["eligible"] != 1 or not r["pair_has_delivery"]
                             or r["ad_source"] != "campaign" or r["request_campaign"] != r["ad_campaign"]],
        "unmatched_child_edges": {
            name: edge["right"]["non_null_unmatched_keys"]
            for name, edge in relationships.items() if edge["right"]["non_null_unmatched_rows"]
        },
        "optional_coverage": {
            edge: {"keys": keys, "case_ids": sorted({
                case for (key,) in keys for case in (
                    [scopes[key]["case_id"]] if edge.startswith("scope_")
                    else cases_by_ad[key] if edge in {"ad_limits", "ad_media"}
                    else [delivered_cases.get(key)]
                ) if case is not None
            })}
            for edge, keys in optional_unmatched.items()
        },
        "comparison_multi_case_ids": sorted(cid for cid, count in case_count.items() if count > 1),
        "comparison_membership_source_mismatches": source_errors,
        "arm_label_counts": dict(Counter(r["arm_id"] for r in tables["arms"])),
        "peer_ad_cases_are_campaign_candidates": True,
    }


def amounts(rows):
    valid_secondary = [r for r in rows if r["numerator"] is not None and r["denominator"]]
    measured = [r["outcomes"] for r in rows if r["outcomes"] is not None]
    return {
        "joined_rows": len(rows), "distinct_deliveries": len({r["delivery_id"] for r in rows}),
        "spend_cents": sum(r["spend_cents"] for r in rows),
        "outcomes": sum(measured) if measured else None,
        "numerator": sum(r["numerator"] for r in valid_secondary) if valid_secondary else None,
        "denominator": sum(r["denominator"] for r in valid_secondary) if valid_secondary else None,
    }


def fanout_report(safe, exact, wide):
    views = {
        "one_row_per_delivery": {k: amounts(v) for (k,), v in group(safe, "case_id").items()},
        "unreduced_exact_labels": {row["case_id"]: row for row in exact},
        "wide_visible_join": {row["case_id"]: row for row in wide},
    }
    safe_by_case = views["one_row_per_delivery"]
    columns = ("joined_rows", "distinct_deliveries", "spend_cents", "outcomes", "numerator", "denominator")
    summaries = {}
    for name, rows in views.items():
        summaries[name] = {
            "totals": {field: sum(r[field] for r in rows.values() if r[field] is not None)
                       for field in columns},
            "changed_case_ids_by_field": {
                field: sorted(c for c, r in rows.items() if r[field] != safe_by_case[c][field])
                for field in columns
            },
        }
    return {
        "warning": "Release-wide sums are arithmetic diagnostics across unrelated measures, not marketing KPIs.",
        "summaries": summaries, "by_case": views,
    }


def limit_sensitivity(db, queries, rows):
    def per_horizon(records, horizon):
        selected = {}
        for pair, limits in group(records, "scope_id", "ad_id").items():
            visible = [r for r in limits if r["effective_on"] <= horizon]
            if visible:
                best = max((r["effective_on"], r["reported_on"]) for r in visible)
                selected["/".join(pair)] = sorted(r["limit_id"] for r in visible
                    if (r["effective_on"], r["reported_on"]) == best)
        return selected

    result = {}
    for (case,), records in sorted(group(rows, "case_id").items()):
        first = records[0]
        current = per_horizon(records, first["as_of"])
        deadline = per_horizon(records, first["decision_deadline"])
        result[case] = {
            "as_of": first["as_of"], "deadline": first["decision_deadline"],
            "from_as_of": current, "from_deadline": deadline,
            "changed_pairs": sorted(k for k in current.keys() | deadline.keys() if current.get(k) != deadline.get(k)),
            "published_but_effective_after_as_of_ids": [r["limit_id"] for r in records
                                                      if r["effective_on"] > first["as_of"]],
            "effective_after_deadline_ids": [r["limit_id"] for r in records
                                             if r["effective_on"] > first["decision_deadline"]],
            "visible_future_versions": [r for r in records if r["effective_on"] > first["as_of"]],
        }
    examples = {}
    for case in ("case_100", "case_59", "case_01", "case_126"):
        examples[case] = {}
        if case not in result:
            continue
        for field, key in (("as_of", "from_as_of"), ("deadline", "from_deadline")):
            bindings = {"case_id": case, "rollout_date": result[case][field]}
            selected = audit_query(db, queries, "limits_at_rollout_date", LIMIT_AT_HORIZON, bindings)
            assert {r["limit_id"] for r in selected} == {
                identity for ids in result[case][key].values() for identity in ids
            }, case
            examples[case][field] = selected
    return {"by_case": result, "examples": examples}


def coverage_results(facts, tables, safe, limits, comparisons, video, peers, peer_reports):
    bounds = {r["case_id"]: r["as_of"] for r in tables["requests"]}
    coverage = {}
    safe_by_case = group(safe, "case_id")
    for case, fact in sorted(facts.items()):
        visible = safe_by_case.get((case,), [])
        assert all(
            r["delivery_date"] <= r["as_of"]
            and all(v is None or v <= r["as_of"]
                    for v in (r["outcome_reported_on"], r["secondary_reported_on"]))
            for r in visible
        ), case
        eligible = [r for r in visible if r["eligible"] == 1]
        usable = [r for r in eligible if r["outcomes"] is not None and r["numerator"] is not None
                  and r["denominator"] is not None and r["denominator"] > 0]
        coverage[case] = {
            "subset": fact["subset"],
            "eligible_visible_delivery_count": len(eligible),
            "eligible_numeric_pair_count": len(usable),
            "visible_delivery_evidence": {
                r["delivery_id"]: [r["outcome_id"], r["secondary_id"]] for r in visible
            },
        }
    for name, data, columns, date_col in (
        ("scopes", [r for r in tables["case_scopes"] if r["case_id"]], ("scope_id",), None),
        ("limit_versions", limits, ("limit_id",), "reported_on"),
        ("comparison_memberships", comparisons, ("comparison_id", "arm_id", "delivery_id"), "reported_on"),
        ("video_reports", video, ("segment_report_id",), "reported_on"),
        ("peer_deliveries", peers, ("delivery_id",), "delivery_date"),
        ("peer_reports", peer_reports, ("family", "report_id"), "reported_on"),
    ):
        if date_col:
            assert all(r[date_col] <= bounds[r["case_id"]] for r in data), name
        by_case = group(data, "case_id")
        for case in coverage:
            coverage[case][name] = ["/".join(r[c] for c in columns) for r in by_case.get((case,), [])]
    return coverage


def worked_validation(tables, safe, comparisons, ownership, requests):
    safe_pairs = group(safe, "case_id", "scope_id", "ad_id")
    delivery_owner = {r["delivery_id"]: r for r in ownership["delivery"]}
    source_index = defaultdict(list)
    for table, key in {
        **{t: ids[0] for t, ids in KEYS.items() if t != "ab_tests"},
        "requests": "case_id", "comparisons": "comparison_id",
    }.items():
        for row in tables[table]:
            source_index[row[key]].append((table, row))
    test_groups = group(comparisons, "case_id", "comparison_id", "arm_id")
    safe_rows = {r["delivery_id"]: r for r in safe}
    expected = {
        ("case_01", "ab-test_01", "arm_01"): (7200, 12, 3, 25),
        ("case_01", "ab-test_01", "arm_02"): (7200, 8, 1, 25),
        ("case_32", "ab-test_32", "arm_01"): (3600, 18, 2, 100),
        ("case_32", "ab-test_32", "arm_02"): (3600, 12, 3, 100),
    }
    arms = []
    for item in tables["worked_arms"]:
        key = (item["case_id"], item["comparison_id"], item["arm_id"])
        rows = [safe_rows[r["delivery_id"]] for r in test_groups.get(key, [])]
        totals = amounts(rows)
        assert tuple(totals[k] for k in ("spend_cents", "outcomes", "numerator", "denominator")) == expected[key]
        arms.append({"key": key, "totals": totals,
                     "rows": [{k: r[k] for k in ("delivery_id", "ad_id", "outcome_id", "secondary_id")}
                              for r in rows]})

    scopes = {r["scope_id"]: r for r in tables["case_scopes"]}
    ads = {r["ad_id"]: r for r in tables["ads"]}
    cases = {}
    for sample in tables["worked"]:
        case = sample["case_id"]
        cutoff, campaign = requests[case]["as_of"], requests[case]["campaign_id"]
        counts, unmatched, outside, mismatches = Counter(), [], [], []
        for item in json.loads(sample["evidence_refs_json"]):
            identity = item["source_id"]
            targets = source_index[identity]
            if len(targets) != 1:
                unmatched.append(identity)
                continue
            table, row = targets[0]
            counts[table] += 1
            if table == "comparisons":
                attached = any(key[0] == case and key[1] == identity for key in test_groups)
            elif table == "ads":
                attached = row["campaign_id"] == campaign
            elif table in {"requests", "case_scopes"}:
                attached = row["case_id"] == case
            elif table == "ad_limits":
                attached = scopes[row["scope_id"]]["case_id"] == case and row["reported_on"] <= cutoff
            else:
                owner = delivery_owner[row["delivery_id"]]
                attached = (owner["case_id"] == case or
                            (owner["ad_source"] == "peer" and owner["campaign_id"] == campaign))
                attached = (attached and owner["delivery_date"] <= cutoff
                            and row.get("reported_on", owner["delivery_date"]) <= cutoff)
            if not attached:
                outside.append(identity)
        bad_allocations = []
        for item in json.loads(sample["allocations_json"]):
            scope_id, ad_id = item["scope"]["scope_id"], item["ad_variant_id"]
            if (scopes[scope_id]["case_id"] != case or scopes[scope_id]["eligible"] != 1
                    or ads[ad_id]["campaign_id"] != campaign or ads[ad_id]["ad_source"] != "campaign"
                    or (case, scope_id, ad_id) not in safe_pairs):
                bad_allocations.append([scope_id, ad_id])
        for item in json.loads(sample["decision_metrics_json"]):
            scope, ad = item["scope"]["scope_id"], item["ad_variant_id"]
            rows = safe_pairs.get((case, scope, ad), [])
            totals = amounts(rows)
            differences = []
            for key, value in (("spend_usd", Decimal(totals["spend_cents"]) / 100),
                               ("qualifying_outcomes", totals["outcomes"])):
                if key in item and item[key] is not None and Decimal(str(item[key])) != value:
                    differences.append(key)
            if not rows or differences:
                mismatches.append({"scope_id": scope, "ad_id": ad, "has_case_delivery": bool(rows),
                                   "differing_fields": differences, "audited": totals,
                                   "worked": {key: item[key] for key in differences}})
        cases[case] = {
            "resolved_citations_by_table": dict(counts), "unmatched_citations": unmatched,
            "citations_outside_case_or_cutoff": outside, "allocation_identity_issues": bad_allocations,
            "metric_primitive_differences": mismatches,
        }
    creative_refs = []
    for row in tables["worked_creatives"]:
        case, ad_id, identity = row["case_id"], row["ad_id"], row["source_id"]
        request = requests[case]
        ad_matches = ad_id is None or ads.get(ad_id, {}).get("campaign_id") == request["campaign_id"]
        targets = source_index.get(identity, [])
        source_matches = identity is None
        if len(targets) == 1:
            table, source = targets[0]
            if table == "ads":
                source_matches = source["ad_id"] == ad_id
            elif table == "video_segment_metrics":
                owner = delivery_owner[source["delivery_id"]]
                source_matches = (
                    owner["ad_id"] == ad_id and owner["case_id"] == case
                    and owner["delivery_date"] <= request["as_of"] and source["reported_on"] <= request["as_of"]
                )
        creative_refs.append({**row, "ad_matches_campaign": ad_matches, "optional_source_matches": source_matches})
    return {"by_case": cases, "reproduced_analyzed_arms": arms, "creative_references": creative_refs}


def main():
    queries = {}
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        requests, briefs, facts = bootstrap(db)

        def run(name, sql):
            return audit_query(db, queries, name, sql)

        tables = {table: run("read_" + table, f"SELECT * FROM {table}.{table} ORDER BY {', '.join(key)}")
                  for table, key in KEYS.items()}
        ownership = {name: run("ownership_" + name, sql) for name, sql in OWNERSHIP.items()}
        weak_keys = {name: run(name, sql) for name, sql in WEAK_KEYS.items()}
        tables["comparison_cases"] = [
            {"case_id": case, "comparison_id": comparison}
            for case, comparison in group(ownership["comparisons"], "case_id", "comparison_id")
        ]
        tables["delivery_pairs"] = [
            {"scope_id": scope, "ad_id": ad}
            for scope, ad in sorted(group(tables["delivery_report"], "scope_id", "ad_id"))
        ]
        file_edges(tables, requests, briefs, facts)
        relationships = matrix(tables)
        safe = run("case_visible_snapshots", SAFE)
        limits = run("visible_limit_versions", LIMIT_VERSIONS)
        comparisons = run("comparison_memberships", COMPARISON)
        video = run("visible_video_intervals", VIDEO)
        peers = run("peer_delivery_candidates", PEERS)
        peer_reports = run("peer_published_reports_separate", PEER_REPORTS)
        fanout = fanout_report(safe, run("fanout_exact", RAW_EXACT), run("fanout_wide", RAW_ALL))
        sensitivity = limit_sensitivity(db, queries, limits)
    assert len(safe) == len({(r["case_id"], r["delivery_id"]) for r in safe})
    coverage = coverage_results(facts, tables, safe, limits, comparisons, video, peers, peer_reports)
    result = {
        "relationships": relationships, "integrity": ownership_results(ownership, tables, relationships),
        "versions": snapshot_versions(tables), "coverage": coverage, "fanout": fanout,
        "limit_sensitivity": sensitivity,
        "weak_key_results": weak_keys,
        "worked_validation": worked_validation(tables, safe, comparisons, ownership, requests),
        "sql_execution": queries,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    print(f"Wrote {len(coverage)} case audits and {len(relationships)} join profiles to {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
