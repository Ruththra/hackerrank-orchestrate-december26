"""Profile kickoff data and its visibility at every supplied decision cutoff."""

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import combinations
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset"
OUTPUT = ROOT / "analysis/outputs/data_quality.json"
KEYS = {
    "case_scopes": ("scope_id",),
    "ads": ("ad_id",),
    "delivery_report": ("delivery_id",),
    "outcome_reports": ("report_id",),
    "secondary_reports": ("report_id",),
    "ad_limits": ("limit_id",),
    "ab_tests": ("comparison_id", "arm_id", "delivery_id"),
    "video_segment_metrics": ("segment_report_id",),
}
NUMERIC = {
    "case_scopes": ("max_spend_usd",),
    "delivery_report": ("impressions", "clicks", "interactions", "video_starts", "spend_usd"),
    "outcome_reports": ("count",),
    "secondary_reports": ("numerator", "denominator", "window_days"),
    "ad_limits": ("max_spend_usd", "remaining_capacity"),
    "video_segment_metrics": (
        "segment_start_ms", "segment_end_ms", "playbacks_at_start", "playbacks_at_end", "cta_clicks",
    ),
}
DATED_BY = {
    "delivery_report": "delivery_date",
    "outcome_reports": "reported_on",
    "secondary_reports": "reported_on",
    "ad_limits": "reported_on",
    "ad_limits_effective": "effective_on",
    "ab_tests": "reported_on",
    "video_segment_metrics": "reported_on",
}


def group(rows, *columns):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[column] for column in columns)].append(row)
    return groups


def record_id(table, row):
    return "/".join(row[column] for column in KEYS[table])


def read_tables():
    tables, queries = {}, {}
    for table, key in KEYS.items():
        path = DATASET / f"{table}.sqlite"
        sql = f"SELECT * FROM {table} ORDER BY {', '.join(key)}"
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok", path
            tables[table] = [dict(row) for row in db.execute(sql)]
        queries[table] = ["PRAGMA quick_check", sql]
    return tables, queries


def read_csv(name):
    with (DATASET / name).open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        return reader.fieldnames, list(reader)


def calendar(value):
    return date.fromisoformat(value)


def days(start, end):
    return (calendar(end) - calendar(start)).days


def summarize(values):
    values = sorted(values)
    if not values:
        return {"count": 0}
    return {
        "count": len(values), "zero": values.count(0), "min": values[0],
        "p50": values[(len(values) - 1) // 2], "p95": values[(len(values) - 1) * 95 // 100],
        "max": values[-1],
    }


def number(value):
    try:
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def requests_and_briefs():
    briefs = {}
    for path in sorted((DATASET / "campaign_briefs").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        fields = dict(re.findall(r"^- \*\*([^*]+)\*\* (.+)$", text, re.M))
        campaign = fields.get("Campaign ID", "").strip("`")
        assert campaign and campaign not in briefs, path
        total = re.fullmatch(r"USD ([0-9.]+)\.", fields.get("Total budget", ""))
        allowance = re.fullmatch(r"Up to USD ([0-9.]+) of the total\.", fields.get("Testing allowance", ""))
        briefs[campaign] = {
            "path": path.name, "fields": fields,
            "parsed_total_budget_usd": total[1] if total else None,
            "parsed_testing_allowance_usd": allowance[1] if allowance else None,
        }

    headers, requests, checks = {}, {}, {}
    for name, subset in (("marketing_requests.csv", "scored"), ("sample_marketing_requests.csv", "sample")):
        headers[subset], rows = read_csv(name)
        for row in rows:
            case = row["case_id"]
            assert case not in requests, case
            requests[case] = row
            issues = []
            required = set(headers[subset]) - {"outcome_value_usd", "incentive_cost_usd"}
            issues.extend(f"missing_{col}" for col in sorted(required) if not (row.get(col) or "").strip())
            if None in row:
                issues.append("extra_csv_fields")
            if row["campaign_id"] not in briefs:
                issues.append("missing_brief")
            try:
                if days(row["as_of"], row["decision_deadline"]) < 0:
                    issues.append("deadline_before_cutoff")
            except ValueError:
                issues.append("invalid_date")
            for col in ("budget_usd", "secondary_limit_pct", "outcome_value_usd", "incentive_cost_usd"):
                if row[col] or col in required:
                    value = number(row[col])
                    if value is None or value < 0 or (col == "secondary_limit_pct" and value > 100):
                        issues.append(f"invalid_{col}")
            brief_total = briefs.get(row["campaign_id"], {}).get("parsed_total_budget_usd")
            request_budget = number(row["budget_usd"])
            if brief_total and request_budget is not None and request_budget > Decimal(brief_total):
                issues.append("request_exceeds_campaign_total")
            if row["secondary_operator"] not in {"<=", ">="}:
                issues.append("unexpected_secondary_operator")
            if row["objective"] not in {"net_value", "cost_per_outcome", "max_confirmed_outcomes"}:
                issues.append("unexpected_objective")
            checks[case] = {"subset": subset, "issues": issues}
    return requests, briefs, checks, headers


class Evidence:
    def __init__(self, tables, requests):
        self.tables = tables
        self.requests = requests
        self.scopes = {r["scope_id"]: r for r in tables["case_scopes"]}
        self.deliveries = {r["delivery_id"]: r for r in tables["delivery_report"]}
        self.ads = {r["ad_id"]: r for r in tables["ads"]}
        self.scope_deliveries = group(tables["delivery_report"], "scope_id")
        self.case_scopes = group(tables["case_scopes"], "case_id")
        self.ad_deliveries = group(tables["delivery_report"], "ad_id")
        self.campaign_cases = group(requests.values(), "campaign_id")
        self.by_delivery = {
            t: group(tables[t], "delivery_id") for t in (
                "outcome_reports", "secondary_reports", "ab_tests", "video_segment_metrics",
            )
        }
        self.tests = group(tables["ab_tests"], "comparison_id")
        self.scope_limits = group(tables["ad_limits"], "scope_id")
        self.peers = defaultdict(list)
        for row in tables["delivery_report"]:
            ad = self.ads.get(row["ad_id"])
            if ad and ad["ad_source"] == "peer":
                self.peers[ad["campaign_id"]].append(row)

    def cases_for(self, table, row):
        if table == "ads":
            cases = {
                case for delivery in self.ad_deliveries.get((row["ad_id"],), [])
                for case in self.cases_for("delivery_report", delivery)
            }
            return cases or {
                request["case_id"] for request in self.campaign_cases.get((row["campaign_id"],), [])
            }
        if "scope_id" not in row:
            delivery = self.deliveries.get(row["delivery_id"])
            return self.cases_for("delivery_report", delivery) if delivery else set()
        scope = self.scopes.get(row["scope_id"])
        if scope and scope["case_id"]:
            return {scope["case_id"]}
        ad_ids = [row["ad_id"]] if "ad_id" in row else [
            d["ad_id"] for d in self.scope_deliveries.get((row["scope_id"],), [])
        ]
        return {
            request["case_id"] for ad_id in ad_ids if ad_id in self.ads
            and self.ads[ad_id]["ad_source"] == "peer"
            for request in self.campaign_cases.get((self.ads[ad_id]["campaign_id"],), [])
        }


def latest_label(rows, label_column, label, cutoff, stage=None):
    matching = [
        r for r in rows if r[label_column] == label
        and (stage is None or r["stage"] == stage) and r["reported_on"] <= cutoff
    ]
    return max(matching, key=lambda r: r["reported_on"], default=None)


def metric_state(row, count_column):
    if row is None:
        return "missing_visible_match"
    if row[count_column] is None:
        return "pending" if row["settles_on"] else "null_without_settlement"
    if count_column == "numerator" and row["denominator"] in (None, 0):
        return "unavailable_denominator"
    return "visible_zero" if row[count_column] == 0 else "visible_positive"


def case_quality(e, facts):
    for case, request in sorted(e.requests.items()):
        cutoff = request["as_of"]
        scopes = e.case_scopes.get((case,), [])
        local = [d for s in scopes for d in e.scope_deliveries.get((s["scope_id"],), [])]
        comparisons = {
            r["comparison_id"] for d in local
            for r in e.by_delivery["ab_tests"].get((d["delivery_id"],), [])
        }
        companion = [
            e.deliveries[r["delivery_id"]] for test in sorted(comparisons)
            for r in e.tests[(test,)] if r["delivery_id"] in e.deliveries
        ]
        peers = e.peers.get(request["campaign_id"], [])
        limits = [r for s in scopes for r in e.scope_limits.get((s["scope_id"],), [])]
        future, eligible_states, comparison_evidence = {}, [], []
        touched = {d["delivery_id"] for d in local}
        for bucket, deliveries, limit_rows in (
            ("direct", local, limits), ("comparison_companion", companion, []),
            ("campaign_peer_candidate", peers, []),
        ):
            unique = {d["delivery_id"]: d for d in deliveries}
            if bucket != "direct":
                unique = {key: d for key, d in unique.items() if key not in touched}
                touched.update(unique)
            families = {
                "delivery_report": list(unique.values()), "ad_limits": limit_rows,
                "ad_limits_effective": [
                    r for r in limit_rows if r["reported_on"] <= cutoff
                ],
            }
            families.update({
                t: [r for key in sorted(unique) for r in lookup.get((key,), [])]
                for t, lookup in e.by_delivery.items()
            })
            future[bucket] = {
                t: sorted({record_id(t.removesuffix("_effective"), r) for r in rows
                           if r[DATED_BY[t]] > cutoff})
                for t, rows in families.items()
            }

        def status(delivery_id):
            primary = latest_label(e.by_delivery["outcome_reports"].get((delivery_id,), []),
                                   "event", request["success_event"], cutoff, "outcome")
            secondary = latest_label(e.by_delivery["secondary_reports"].get((delivery_id,), []),
                                     "metric", request["secondary_metric"], cutoff)
            return {
                "delivery_id": delivery_id,
                "primary": metric_state(primary, "count"),
                "primary_report": primary["report_id"] if primary else None,
                "secondary": metric_state(secondary, "numerator"),
                "secondary_report": secondary["report_id"] if secondary else None,
            }

        visible = {d["delivery_id"] for d in local if d["delivery_date"] <= cutoff}
        eligible_states.extend(
            status(d["delivery_id"]) for d in local
            if d["delivery_id"] in visible and e.scopes[d["scope_id"]]["eligible"] == 1
            and e.ads.get(d["ad_id"], {}).get("ad_source") == "campaign"
            and e.ads[d["ad_id"]]["campaign_id"] == request["campaign_id"]
        )
        for comparison_id in sorted(comparisons):
            test = e.tests[(comparison_id,)]
            expected = sorted({r["arm_id"] for r in test})
            available = [
                r for r in test if r["reported_on"] <= cutoff and r["delivery_id"] in e.deliveries
                and e.deliveries[r["delivery_id"]]["delivery_date"] <= cutoff
            ]
            states = [{"arm_id": r["arm_id"], **status(r["delivery_id"])} for r in available]
            comparison_evidence.append({
                "comparison_id": comparison_id, "expected_arms": expected,
                "visible_arms": sorted({r["arm_id"] for r in available}),
                "membership_rows": len(test), "visible_membership_rows": len(available),
                "visible_delivery_status": states,
            })

        facts[case].update({
            "campaign_id": request["campaign_id"], "as_of": cutoff,
            "scopes": len(scopes), "eligible_scopes": sum(s["eligible"] == 1 for s in scopes),
            "direct_deliveries": len(local), "visible_direct_deliveries": len(visible),
            "eligible_visible_delivery_status": eligible_states, "comparisons": comparison_evidence,
            "future_records": future,
        })


def table_profiles(tables):
    profiles = {}
    for name, rows in tables.items():
        columns = rows[0].keys()
        exact_groups = group(rows, *columns)
        profiles[name] = {
            "rows": len(rows),
            "null_by_column": {c: sum(r[c] is None for r in rows) for c in columns},
            "blank_by_column": {c: sum(r[c] == "" for r in rows) for c in columns},
            "exact_duplicate_rows_beyond_first": sum(len(v) - 1 for v in exact_groups.values()),
            "date_bounds": {
                c: date_profile([r[c] for r in rows if r[c] is not None])
                for c in columns if c.endswith(("_date", "_on"))
            },
            "numeric": {
                c: summarize([r[c] for r in rows if isinstance(r[c], (int, float))])
                for c in NUMERIC.get(name, ())
            },
        }
    return profiles


def date_profile(values):
    invalid = []
    for value in sorted(set(values)):
        try:
            valid = calendar(value).isoformat() == value
        except (TypeError, ValueError):
            valid = False
        if not valid:
            invalid.append(value)
    return {"min": min(values, default=None), "max": max(values, default=None), "invalid": invalid}


def worked_checks(e, facts):
    template, _ = read_csv("output.csv")
    header, rows = read_csv("sample_output.csv")
    assert header == template
    assert {r["case_id"] for r in rows} == {k for k, v in facts.items() if v["subset"] == "sample"}
    citations = {}
    for table in ("delivery_report", "outcome_reports", "secondary_reports", "ad_limits", "video_segment_metrics"):
        citations.update({record_id(table, r): (table, r[DATED_BY[table]]) for r in e.tables[table]})
    citations.update({
        comparison: ("ab_tests", max(row["reported_on"] for row in rows))
        for (comparison,), rows in e.tests.items()
    })
    return [
        worked_row(e, row, header, citations) for row in rows
    ]


def worked_row(e, row, header, citations):
    case = row["case_id"]
    request = e.requests[case]
    arrays = {col: json.loads(row[col], parse_float=Decimal) for col in header if col.endswith("_json")}
    assert all(isinstance(items, list) and all(isinstance(item, dict) for item in items)
               for items in arrays.values()), case
    allocations = arrays["allocations_json"]
    spent = sum(Decimal(str(item["allocation_usd"])) for item in allocations)
    budget_delta = spent + Decimal(row["unallocated_budget_usd"]) - Decimal(request["budget_usd"])
    refs = [item["source_id"] for item in arrays["evidence_refs_json"]]
    return {
        "case_id": case,
        "budget_delta_usd": str(budget_delta),
        "negative_amounts": sum(item["allocation_usd"] < 0 for item in allocations)
        + (Decimal(row["unallocated_budget_usd"]) < 0),
        "noneligible_allocations": [
            item["scope"]["scope_id"] for item in allocations
            if e.scopes.get(item["scope"]["scope_id"], {}).get("eligible") != 1
            or e.scopes[item["scope"]["scope_id"]]["case_id"] != case
        ],
        "dated_citations_after_cutoff": [
            {"source_id": ref, "table": citations[ref][0], "date": citations[ref][1]}
            for ref in sorted(set(refs)) if ref in citations and citations[ref][1] > request["as_of"]
        ],
        "refs_outside_direct_date_lookup": sorted(set(refs) - citations.keys()),
        "array_counts": {key: len(items) for key, items in arrays.items()},
    }


def structural_findings(e, emit):
    tables = e.tables
    for table, rows in tables.items():
        nonnumeric = [
            r for r in rows if any(r[c] is not None and (number(r[c]) is None or number(r[c]) < 0)
                                  for c in NUMERIC.get(table, ()))
        ]
        if nonnumeric:
            emit("numeric_domain_" + table, "High", table, NUMERIC[table], nonnumeric,
                 "Invalid or negative quantities can corrupt metric and cap calculations.",
                 "Isolate the flagged values and preserve their source records.", "potential_defect")
    emit("delivery_count_bounds", "High", "delivery_report",
         ("impressions", "clicks", "interactions", "video_starts"),
         [r for r in tables["delivery_report"] if any(
             (r[c] or 0) > r["impressions"] for c in ("clicks", "interactions", "video_starts")
         )], "Implausible delivery engagement can distort comparative metrics.",
         "Check metric definitions before treating impressions as a universal denominator.", "potential_defect")
    emit("secondary_zero_denominator", "High", "secondary_reports", ("denominator", "numerator"),
         [r for r in tables["secondary_reports"] if r["denominator"] == 0],
         "A zero denominator makes the guardrail rate undefined.",
         "Emit unavailable and a NULL limit verdict for undefined rates.")
    emit("secondary_count_bounds", "High", "secondary_reports", ("numerator", "denominator", "window_days"),
         [r for r in tables["secondary_reports"] if r["numerator"] is not None
          and (r["denominator"] is None or r["numerator"] > r["denominator"])],
         "An invalid ratio can produce a false limit pass.",
         "Treat the source as unusable for the limit check.", "potential_defect")
    emit("measured_before_nominal_window", "High", "secondary_reports",
         ("delivery_id", "window_days", "reported_on", "numerator"),
         [r for r in tables["secondary_reports"] if r["numerator"] is not None
          and r["delivery_id"] in e.deliveries
          and days(e.deliveries[r["delivery_id"]]["delivery_date"], r["reported_on"]) < r["window_days"]],
         "Treating short observation windows as mature can understate a guardrail.",
         "Check the report's stated window and whether the source measurement is usable.", "potential_defect")
    for table, count in (("outcome_reports", "count"), ("secondary_reports", "numerator")):
        rows = tables[table]
        emit("pending_" + table, "High", table, (count, "settles_on", "reported_on"),
             [r for r in rows if r[count] is None and r["settles_on"] is not None],
             "Pending results can be mistaken for zero or replaced with a future report.",
             "Use pending until a usable snapshot is published by the cutoff.")
        emit("unknown_" + table, "Medium", table, (count, "settles_on", "reported_on"),
             [r for r in rows if r[count] is None and r["settles_on"] is None],
             "An unknown count without a settlement date can be mistaken for a confirmed zero.",
             "Distinguish unavailable from pending with a known settlement date.")
    for table in e.by_delivery:
        emit("published_before_delivery_" + table, "High", table, ("delivery_id", "reported_on"),
             [r for r in tables[table] if r["delivery_id"] in e.deliveries
              and r["reported_on"] < e.deliveries[r["delivery_id"]]["delivery_date"]],
             "A report that predates its delivery needs a timing explanation.",
             "Check both the delivery and publication timestamps.", "potential_defect")

    grains = {
        "case_scopes": tuple(c for c in tables["case_scopes"][0] if c != "scope_id"),
        "ads": tuple(c for c in tables["ads"][0] if c != "ad_id"),
        "delivery_report": ("scope_id", "ad_id", "delivery_date"),
        "outcome_reports": ("delivery_id", "event"),
        "secondary_reports": ("delivery_id", "metric"),
        "ad_limits": ("scope_id", "ad_id"),
        "ab_tests": ("comparison_id", "arm_id"),
        "video_segment_metrics": ("delivery_id", "segment_start_ms", "segment_end_ms"),
    }
    for table, columns in grains.items():
        repeats = [rows for rows in group(tables[table], *columns).values() if len(rows) > 1]
        emit("repeated_grain_" + table, "High" if table in ("ad_limits", "outcome_reports", "secondary_reports")
             else "Medium", table, columns, [r for g in repeats for r in g],
             "Collapsing IDs or summing rows at this coarser grain can distort evidence.",
             "Retain source identifiers. Resolve versions or verify cohort separability before aggregating.",
             details={"group_count": len(repeats),
                      "record_groups": [[record_id(table, row) for row in g] for g in repeats]})


def metric_findings(e, emit):
    outcomes = e.tables["outcome_reports"]
    for table, label, value in (
        ("outcome_reports", "event", "count"), ("secondary_reports", "metric", "numerator"),
    ):
        groups = group(e.tables[table], "delivery_id", label)
        lower = []
        for rows in groups.values():
            measured = sorted((r for r in rows if r[value] is not None), key=lambda r: r["reported_on"])
            lower.extend((a, b) for a, b in zip(measured, measured[1:]) if b[value] < a[value])
        emit("downward_revision_" + table, "High", table, (label, value, "reported_on"),
             [b for a, b in lower], "Summing snapshots or choosing the largest result inflates performance.",
             "Use case-visible signed revisions and check whether definitions or denominators changed.",
             details={"pairs": lower})
    competing = []
    for rows in group(outcomes, "delivery_id", "event").values():
        definitions = {r["measurement_definition"] for r in rows if r["measurement_definition"]}
        if len(definitions) > 1:
            competing.extend(rows)
    emit("measurement_definition_versions", "High", "outcome_reports",
         ("delivery_id", "event", "measurement_definition", "reported_on"), competing,
         "A cumulative, partial, or placeholder definition can change the apparent winning arm.",
         "Read the visible definition and qualifying rule before selecting the report.")
    notes = ("placeholder", "partial", "incomplete", "final day", "old dashboard", "replacing")
    emit("measurement_note_flags", "High", "outcome_reports", ("measurement_definition", "event", "stage"),
         [r for r in outcomes if any(x in (r["measurement_definition"] or "").casefold() for x in notes)],
         "Provisional or legacy dashboard evidence can be mistaken for the qualifying outcome.",
         "Review literal definitions. Keyword flags alone do not settle comparability.",
         details={"case_insensitive_substrings": notes})

    for table, label, requested_label in (
        ("outcome_reports", "event", "success_event"),
        ("secondary_reports", "metric", "secondary_metric"),
    ):
        collisions = []
        for r in e.tables[table]:
            if table == "outcome_reports" and r["stage"] != "outcome":
                continue
            for case in sorted(e.cases_for(table, r)):
                # Apply only the direct case association for metric-label consistency.
                d = e.deliveries.get(r["delivery_id"])
                scope = e.scopes.get(d["scope_id"]) if d else None
                if scope and scope["case_id"] == case and e.requests[case][requested_label] != r[label]:
                    collisions.append(r)
        emit("alternate_label_" + table, "High", table, ("delivery_id", label, "reported_on"), collisions,
             "A related event or metric may have a different definition, denominator, or limit direction.",
             "Match the exact requested label and outcome stage. Keep alternate labels as separate evidence.")


def placement_findings(e, emit):
    scopes, limits = e.tables["case_scopes"], e.tables["ad_limits"]
    emit("detached_scope", "Medium", "case_scopes", ("case_id", "eligible", "max_spend_usd"),
         [r for r in scopes if r["case_id"] is None],
         "Detached peer evidence can be mistaken for fundable inventory.",
         "Require case association and explicit scope eligibility for rollout.")
    emit("scope_eligibility_limits", "High", "case_scopes", ("eligible", "max_spend_usd"),
         [r for r in scopes if (r["eligible"] == 0 and r["max_spend_usd"] is not None)
          or (r["eligible"] == 1 and r["max_spend_usd"] in (None, 0))],
         "Eligibility, lack of a scope cap, and zero cap have different budget effects.",
         "Check explicit eligibility before caps. Treat NULL as no supplied scope cap.")
    emit("limited_or_blocked_ads", "High", "ad_limits", ("max_spend_usd", "remaining_capacity", "reason"),
         [r for r in limits if r["max_spend_usd"] == 0 or r["remaining_capacity"] is not None],
         "Zero capacity or spend, and capacity measured in units, can invalidate an otherwise eligible allocation.",
         "Apply the current applicable cap and read its reason. Keep outcome capacity and USD separate.")
    emit("future_effective_limit", "High", "ad_limits", ("reported_on", "effective_on", "reason"),
         [r for r in limits if r["effective_on"] > r["reported_on"]],
         "A visible future release can be applied too early.",
         "Separate publication visibility from rollout applicability.")
    emit("next_cycle_finance", "High", "ad_limits", ("reason", "reported_on", "effective_on"),
         [r for r in limits if "next-cycle finance revision" in r["reason"].casefold()],
         "A next-cycle contribution can reverse the current full-reservation decision.",
         "Use signed terms applicable to the requested reservation as of the cutoff.")
    for label, predicate, columns in (
        ("peer_creatives", lambda r: r["ad_source"] == "peer", ("ad_source", "campaign_id", "brand")),
        ("missing_copy", lambda r: r["ad_copy"] is None, ("ad_copy", "media_path")),
        ("missing_cta", lambda r: r["cta"] is None, ("cta", "media_path")),
        ("empty_media", lambda r: r["media_path"] == "", ("media_path", "ad_copy")),
        ("unresolved_media", lambda r: any(not (DATASET / p).is_file() for p in r["media_path"].splitlines()),
         ("media_path",)),
    ):
        emit(label, "High" if label in {"peer_creatives", "unresolved_media"} else "Medium", "ads",
             columns, [r for r in e.tables["ads"] if predicate(r)],
             "Confusing peer, copy, CTA or attachment fields can change creative fitness and evidence use.",
             "Preserve absent fields and resolve ordered media paths. Use peer rows for comparable evidence only.",
             "potential_defect" if label == "unresolved_media" else "competition_scenario")


def video_and_comparison_findings(e, emit):
    segments = e.tables["video_segment_metrics"]
    overlap, boundary = [], []
    for rows in group(segments, "delivery_id").values():
        ordered = sorted(rows, key=lambda r: (r["segment_start_ms"], r["segment_end_ms"], r["segment_report_id"]))
        for a, b in combinations(ordered, 2):
            if a["segment_end_ms"] > b["segment_start_ms"]:
                overlap.append((a, b))
            if (a["segment_end_ms"] == b["segment_start_ms"]
                    and a["playbacks_at_end"] != b["playbacks_at_start"]):
                boundary.append((a, b))
    for key, pairs in (("overlap", overlap), ("boundary_mismatch", boundary)):
        emit("video_" + key, "High", "video_segment_metrics",
             ("delivery_id", "segment_start_ms", "segment_end_ms", "playbacks_at_start", "playbacks_at_end", "reported_on"),
             [r for pair in pairs for r in pair], "Combining overlapping or discontinuous counts can double-count playback.",
             "Use individual visible intervals and verify cohort and publication before combining.",
             details={"pairs": [[a["segment_report_id"], b["segment_report_id"]] for a, b in pairs],
                      "same_publication_pairs": sum(a["reported_on"] == b["reported_on"] for a, b in pairs)})
    emit("video_count_bounds", "High", "video_segment_metrics",
         ("segment_start_ms", "segment_end_ms", "playbacks_at_start", "playbacks_at_end", "cta_clicks"),
         [r for r in segments if r["segment_end_ms"] <= r["segment_start_ms"]
          or r["playbacks_at_end"] > r["playbacks_at_start"] or (r["cta_clicks"] or 0) > r["playbacks_at_start"]],
         "Impossible or event-versus-viewer counts can undermine video interpretation.",
         "Inspect the counter definition before interpreting rates.", "potential_defect")

    designs = e.tables["ab_tests"]
    emit("comparison_missing_arm_release", "High", "ab_tests", ("comparison_id", "arm_id", "delivery_id"),
         [r for rows in e.tests.values() if len({r["arm_id"] for r in rows}) != 2 for r in rows],
         "A comparison with a missing arm cannot support a two-arm conclusion.",
         "Report incomplete evidence until each expected arm is available.")
    emit("comparison_overlap_or_reconciliation", "High", "ab_tests",
         ("assignment_method", "held_fixed", "comparison_id", "arm_id"),
         [r for r in designs if re.search(r"overlap|roster|reconcil|mutually exclusive|deduplic",
                                         r["assignment_method"] + " " + r["held_fixed"], re.I)],
         "Assignment caveats determine whether repeated deliveries can be pooled.",
         "Read the full audit text. Verify disjoint assignment and deduplication before accepting additivity.")
    emit("comparison_verify_actual_treatment", "High", "ab_tests",
         ("changed_element", "held_fixed", "delivery_id"),
         [r for r in designs if re.search(r"verify|traffic handoff|different|also|from .* to .* and", r["changed_element"], re.I)],
         "Planned treatment can differ from what ran, or several elements can vary together.",
         "Cross-check the served catalog, scope, CTA and playback interval before attributing an effect.",
         details={"regex": r"verify|traffic handoff|different|also|from .* to .* and"})
    emit("comparison_randomization_not_explicit", "Medium", "ab_tests", ("assignment_method",),
         [r for r in designs if "random" not in r["assignment_method"].casefold()],
         "A narrative without explicit randomness can be overinterpreted as causal.",
         "Inspect the design and companion arm text. This keyword screen does not prove assignment was nonrandom.")
    emit("comparison_overlap_explicit", "High", "ab_tests", ("assignment_method", "arm_id", "delivery_id"),
         [r for r in designs if "cannot clear household overlap" in r["assignment_method"].casefold()],
         "Extra treatment deliveries can duplicate subjects and reflect responder selection.",
         "Use the documented assignment and reconciliation limits. Avoid pooling ambiguous treatment deliveries.")
    dimension_fields = ("country", "region", "audience", "platform", "channel", "device", "os", "language", "age_band")
    varying_dimensions = []
    for (test_id,), rows in e.tests.items():
        arms = group(rows, "arm_id")
        scope_by_arm = [
            [e.scopes[e.deliveries[r["delivery_id"]]["scope_id"]] for r in arm
             if r["delivery_id"] in e.deliveries and e.deliveries[r["delivery_id"]]["scope_id"] in e.scopes]
            for arm in arms.values()
        ]
        if len(scope_by_arm) >= 2 and all(scope_by_arm):
            differing = [field for field in dimension_fields
                         if len({frozenset(s[field] for s in scopes) for scopes in scope_by_arm}) > 1]
            if differing:
                varying_dimensions.append({"comparison_id": test_id, "fields": differing})
    tests_with_scope_differences = {item["comparison_id"] for item in varying_dimensions}
    emit("comparison_scope_dimensions_differ", "High", "ab_tests",
         ("comparison_id", "arm_id", "delivery_id"),
         [r for r in designs if r["comparison_id"] in tests_with_scope_differences],
         "Placement or audience differences can be the tested factor or confound a creative-only claim.",
         "Compare recorded scope dimensions and identify which factors the actual design isolates.",
         details={"case_scopes_columns": dimension_fields, "comparisons": varying_dimensions})


def reporting_profiles(e):
    reports = {}
    for table in e.by_delivery:
        rows = e.tables[table]
        reports[table] = {
            "delivery_to_publication_days": summarize([
                days(e.deliveries[r["delivery_id"]]["delivery_date"], r["reported_on"])
                for r in rows if r["delivery_id"] in e.deliveries
            ]),
            "publication_to_expected_settlement_days": summarize([
                days(r["reported_on"], r["settles_on"]) for r in rows if r.get("settles_on")
            ]),
        }
    reports["secondary_reports"]["window_days"] = dict(sorted(Counter(
        r["window_days"] for r in e.tables["secondary_reports"]
    ).items()))
    rates = defaultdict(list)
    for row in e.tables["secondary_reports"]:
        if row["denominator"] and row["numerator"] is not None:
            rates[row["metric"]].append(round(100 * row["numerator"] / row["denominator"], 6))
    reports["secondary_reports"]["observed_rate_percent_by_label"] = {
        label: summarize(values) for label, values in sorted(rates.items())
    }
    return reports


def case_findings(e, facts, worked, add):
    for bucket in ("direct", "comparison_companion", "campaign_peer_candidate"):
        for table, column in DATED_BY.items():
            records = {
                case: row["future_records"][bucket][table] for case, row in facts.items()
                if row["future_records"][bucket][table]
            }
            add("cutoff_" + bucket + "_" + table, "Critical" if bucket == "direct" and
                table in {"outcome_reports", "secondary_reports", "ad_limits"} else "High",
                table.removesuffix("_effective"), (column,),
                {record for ids in records.values() for record in ids}, records,
                "A later record could improve apparent evidence, change a cap, or reverse a decision.",
                "Apply the request cutoff before interpreting the record. Validate candidate scope first.",
                details={"case_record_pairs": sum(map(len, records.values())), "by_case": records})

    usable = {"visible_positive", "visible_zero"}
    for metric in ("primary", "secondary"):
        cases = {
            case: [r["delivery_id"] for r in fact["eligible_visible_delivery_status"] if r[metric] not in usable]
            for case, fact in facts.items()
        }
        cases = {case: rows for case, rows in cases.items() if rows}
        table = "outcome_reports" if metric == "primary" else "secondary_reports"
        columns = ("event", "stage", "count") if metric == "primary" else ("metric", "numerator", "denominator")
        add("eligible_visible_" + metric + "_gap", "High", table, columns,
            {delivery for rows in cases.values() for delivery in rows}, cases,
            "An eligible placement may have too little usable evidence to support funding.",
            "Keep unknown and pending statuses visible. Do not substitute nearby records or assign a zero.",
            details={"delivery_ids_by_case": cases})

    incomplete, unsettled = defaultdict(list), defaultdict(list)
    for case, fact in facts.items():
        for test in fact["comparisons"]:
            comparison_id = test["comparison_id"]
            if test["visible_membership_rows"] < test["membership_rows"]:
                incomplete[case].append(comparison_id)
            elif any(any(row[m] not in usable for m in ("primary", "secondary"))
                     for row in test["visible_delivery_status"]):
                unsettled[case].append(comparison_id)
    for key, cases in (("comparison_cutoff_membership_gap", incomplete),
                       ("comparison_visible_metric_gap", unsettled)):
        add(key, "High", "ab_tests/outcome_reports/secondary_reports",
            ("comparison_id", "delivery_id", "reported_on"),
            {test for tests in cases.values() for test in tests}, cases,
            "A complete design at release can have incomplete assignment or metric evidence at decision time.",
            "Expose gaps at arm level. Use only published evidence and avoid declaring an unsupported winner.",
            details={"comparison_ids_by_case": dict(cases)})

    missing_money = [
        case for case, row in e.requests.items() if row["objective"] == "net_value" and not row["outcome_value_usd"]
    ]
    add("net_value_missing_structured_value", "High", "request CSVs/ad_limits",
        ("objective", "outcome_value_usd", "incentive_cost_usd", "question", "reason"),
        missing_money, missing_money, "A default contribution of zero changes the choice of booking.",
        "Use the dated per-ad terms in the request or applicable source narrative where supported.",
        details={"requests": {case: e.requests[case]["question"] for case in sorted(missing_money)}})
    for key, affected in (
        ("request_contract_issues", [case for case, fact in facts.items() if fact["issues"]]),
        ("worked_budget_or_scope", [r["case_id"] for r in worked
                                    if Decimal(r["budget_delta_usd"]) != 0 or r["negative_amounts"]
                                    or r["noneligible_allocations"]]),
            ("worked_future_citations", [r["case_id"] for r in worked if r["dated_citations_after_cutoff"]]),
    ):
        add(key, "High", "request CSVs" if key.startswith("request") else "sample_output.csv",
            ("case_id", "as_of", "budget_usd", "allocations_json", "evidence_refs_json"),
            affected, affected, "A structural or temporal mismatch can invalidate validation results.",
            "Review the identified case checks against the published contract before reusing the example.",
            "potential_defect")


def visibility_summary(facts):
    buckets = ("direct", "comparison_companion", "campaign_peer_candidate")
    output = {}
    for key in (*buckets, "direct_future_publication_only", "any_route"):
        affected = []
        for case, row in facts.items():
            selected = buckets if key == "any_route" else ("direct",) if key.startswith("direct_") else (key,)
            if any(ids for bucket in selected for table, ids in row["future_records"][bucket].items()
                   if key != "direct_future_publication_only" or table != "ad_limits_effective"):
                affected.append(case)
        output[key] = {
            "case_ids": sorted(affected),
            "by_subset": dict(Counter(facts[case]["subset"] for case in sorted(affected))),
        }
    return output


def request_profiles(requests, headers, facts):
    profiles = {}
    for subset, columns in headers.items():
        rows = [r for case, r in requests.items() if facts[case]["subset"] == subset]
        profiles[subset] = {
            "rows": len(rows),
            "blank_by_column": {col: sum(not r[col] for r in rows) for col in columns},
            "objectives": dict(Counter(r["objective"] for r in rows)),
            "secondary_operators": dict(Counter(r["secondary_operator"] for r in rows)),
        }
    return profiles


def main():
    requests, briefs, facts, headers = requests_and_briefs()
    tables, queries = read_tables()
    evidence = Evidence(tables, requests)
    findings = {}

    def add(key, severity, table, columns, records, cases, impact, handling,
            classification="competition_scenario", details=None):
        ids = sorted(set(records))
        case_ids = sorted(set(cases))
        assert key not in findings
        findings[key] = {
            "finding_id": key, "severity": severity, "source": table, "columns": columns,
            "affected_record_count": len(ids), "record_ids": ids, "case_ids": case_ids,
            "scored_case_count": sum(facts[c]["subset"] == "scored" for c in case_ids),
            "sample_case_count": sum(facts[c]["subset"] == "sample" for c in case_ids),
            "classification": classification if ids else "not_observed",
            "potential_scoring_impact": impact, "recommended_handling": handling,
            "details": details or {},
        }

    def emit(key, severity, table, columns, rows, impact, handling,
             classification="competition_scenario", details=None):
        ids = {record_id(table, row) for row in rows}
        cases = {case for row in rows for case in evidence.cases_for(table, row) if case in facts}
        add(key, severity, table, columns, ids, cases, impact, handling, classification, details)

    structural_findings(evidence, emit)
    metric_findings(evidence, emit)
    placement_findings(evidence, emit)
    video_and_comparison_findings(evidence, emit)
    case_quality(evidence, facts)
    worked = worked_checks(evidence, facts)
    case_findings(evidence, facts, worked, add)
    hashes = {
        path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(DATASET.rglob("*")) if path.is_file()
    }
    media_hashes = defaultdict(list)
    for path, digest in hashes.items():
        if path.startswith("dataset/media/"):
            media_hashes[digest].append(path)
    duplicate_media = [paths for paths in media_hashes.values() if len(paths) > 1]
    paths = {path for group_paths in duplicate_media for path in group_paths}
    cases = {
        case for ad in tables["ads"] if any("dataset/" + p in paths for p in ad["media_path"].splitlines())
        for case in evidence.cases_for("ads", ad) if case in facts
    }
    add("byte_identical_media", "Medium", "ads and dataset/media", ("ad_id", "media_path"), paths, cases,
        "Shared media bytes do not imply identical ad payloads or interchangeable evidence.",
        "Reuse visual inspection by hash while preserving ad, path, scope and delivery identity.",
        details={"path_groups": duplicate_media})
    result = {
        "sql_by_table": queries, "tables": table_profiles(tables), "reporting": reporting_profiles(evidence),
        "request_headers": headers, "briefs": briefs, "cases": facts, "worked_outputs": worked,
        "visibility_summary": visibility_summary(facts),
        "request_profiles": request_profiles(requests, headers, facts),
        "findings": findings,
        "source_sha256": hashes,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
    print(f"Wrote {len(facts)} request profiles and {len(findings)} findings to {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
