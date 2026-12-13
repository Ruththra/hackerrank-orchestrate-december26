"""Independent source and trajectory checks for the model-facing evidence boundary."""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json
from time import perf_counter
import unittest

from agent.evidence import Dataset, open_evidence
from agent.provenance import exact_json, result_digest
from agent.requests import InputMode, load_cases
from agent.tools import ErrorCode, EvidenceTools, ToolName
from agent.trace import verify_replay
from test_relational import RELEASE, source_rows


class StructuredReleaseTests(unittest.TestCase):
    def test_all_requests_use_structured_tools_and_resolve_their_sources(self):
        dataset = Dataset(RELEASE, "december-2026-release")
        database_keys = {
            "ads": ("ad_id",), "case_scopes": ("scope_id",), "delivery_report": ("delivery_id",),
            "outcome_reports": ("report_id",), "secondary_reports": ("report_id",),
            "ad_limits": ("limit_id",), "video_segment_metrics": ("segment_report_id",),
            "ab_tests": ("comparison_id", "arm_id", "delivery_id"),
        }
        raw = {table: {tuple(r[column] for column in columns): r for r in source_rows(table)}
               for table, columns in database_keys.items()}
        reports_by_delivery = {}
        for table in ("outcome_reports", "secondary_reports"):
            by_delivery = defaultdict(list)
            for row in raw[table].values():
                by_delivery[row["delivery_id"]].append(row)
            reports_by_delivery[table] = by_delivery
        sources_by_file = {}
        counts = Counter()
        extra_pages = 0
        timings = defaultdict(list)
        step = perf_counter()
        with open_evidence(dataset) as reader:
            for mode in InputMode:
                registry = load_cases(dataset, mode=mode)
                run = EvidenceTools(dataset, reader, registry)
                for case in registry:
                    req = case.request
                    cutoff = req.as_of.isoformat()
                    tool = run.bind(case)
                    totals = {}
                    for tool_name in ToolName:
                        if tool_name is ToolName.CREATIVE:
                            continue
                        items = []
                        offset = 0
                        while True:
                            arguments = {"offset": offset} if offset else None
                            result = tool.call(tool_name, arguments)
                            self.assertIsNone(result.error, (req.case_id, tool_name, result.error))
                            self.assertEqual(result.case.case_id, req.case_id)
                            self.assertEqual(result.case.as_of, req.as_of)
                            self.assertEqual(result.case.campaign_id, req.campaign_id)
                            record = tool.traces[-1]
                            timings[tool_name.value].append(record.elapsed_ns)
                            self.assertEqual(record.sources, result.sources)
                            counts["calls"] += 1
                            if result.page is None:
                                break
                            self.assertEqual(result.page.offset, offset)
                            items += result.data.items
                            if result.page.next_offset is None:
                                self.assertEqual(len(items), result.page.total)
                                break
                            offset = result.page.next_offset
                            extra_pages += 1
                        totals[tool_name] = items
                    owned = totals[ToolName.OWNED]
                    counts["cases"] += 1
                    counts["deliveries"] += len(owned)
                    independent_spend = sum((Decimal(str(raw["delivery_report"][(item.delivery.delivery_id,)]["spend_usd"]))
                                             for item in owned), Decimal(0))
                    counts["spend"] += independent_spend
                    self.assertEqual(sum(item.delivery.spend_usd for item in owned), independent_spend)
                    ads = {item.ad.ad_id for item in owned}
                    if ads:
                        selected = min(ads)
                        result = tool.call(ToolName.CREATIVE, {"ad_id": selected})
                        self.assertIsNone(result.error)
                        self.assertEqual(result.data.ad_id, selected)
                        self.assertEqual(result.data.copy, raw["ads"][(selected,)]["ad_copy"])
                        self.assertEqual(result.data.cta, raw["ads"][(selected,)]["cta"])
                        timings[ToolName.CREATIVE.value].append(tool.traces[-1].elapsed_ns)
                        counts["calls"] += 1
                    snapshot_ids = set()
                    for d in totals[ToolName.SNAPSHOTS]:
                        for table, label, check in (("outcome_reports", req.success_event, d.outcome),
                                                    ("secondary_reports", req.secondary_metric, d.secondary)):
                            candidates = [
                                row for row in reports_by_delivery[table][d.delivery.delivery_id]
                                if row["reported_on"] <= cutoff and (
                                    (row["event"] == label and row["stage"] == "outcome")
                                    if table == "outcome_reports" else row["metric"] == label
                                )
                            ]
                            latest = max(candidates, key=lambda r: r["reported_on"], default=None)
                            self.assertEqual(check.selected.report_id if check.selected else None,
                                             latest["report_id"] if latest else None)
                            if latest:
                                snapshot_ids.add(latest["report_id"])
                    for placement in totals[ToolName.METRICS]:
                        metric = placement.performance
                        self.assertTrue(set(metric.primary.coverage.selected_report_ids) <= snapshot_ids)
                        self.assertTrue(set(metric.secondary.coverage.selected_report_ids) <= snapshot_ids)
                        deliveries = metric.metrics["historical_spend"].coverage.all_delivery_ids
                        self.assertEqual(metric.metrics["historical_spend"].value,
                                         sum(Decimal(str(raw["delivery_report"][(d,)]["spend_usd"]))
                                             for d in deliveries))
                    for placement in totals[ToolName.GUARDRAILS]:
                        guardrail = placement.validation.secondary
                        counts[guardrail.verdict.value] += 1
                        if guardrail.meets_limit is not None:
                            report_ids = guardrail.metric.coverage.selected_report_ids
                            r, = tuple(raw["secondary_reports"][(key,)] for key in report_ids)
                            ratio = Fraction(100 * r["numerator"], r["denominator"])
                            limit = Fraction(req.secondary_limit_pct)
                            self.assertEqual(guardrail.meets_limit,
                                             ratio <= limit if req.secondary_operator.value == "<=" else ratio >= limit)
                    for trace in tool.traces:
                        self.assertEqual(trace.case.as_of, req.as_of)
                        self.assertEqual(trace.status, "ok")
                        for ref in trace.sources:
                            self.assertEqual(set(ref.evidence_entry()), {"source_id", "detail"})
                            if ref.published_on is not None:
                                self.assertLessEqual(ref.published_on, req.as_of)
                            if ref.source in raw:
                                source = raw[ref.source][ref.key]
                                if "reported_on" in source:
                                    self.assertEqual(ref.published_on.isoformat(), source["reported_on"])
                                if ref.source == "case_scopes":
                                    if trace.tool in (ToolName.PEERS, ToolName.CREATIVE):
                                        self.assertIn(source["case_id"], (None, req.case_id))
                                    else:
                                        self.assertEqual(source["case_id"], req.case_id)
                                if "delivery_id" in source:
                                    upstream = raw["delivery_report"][(source["delivery_id"],)]
                                    owner = raw["case_scopes"][(upstream["scope_id"],)]["case_id"]
                                    self.assertEqual(owner, None if trace.tool is ToolName.PEERS else req.case_id)
                                elif ref.source == "ads":
                                    self.assertEqual(source["campaign_id"], req.campaign_id)
                                elif ref.source == "ad_limits":
                                    self.assertEqual(raw["case_scopes"][(source["scope_id"],)]["case_id"], req.case_id)
                            elif ref.source == "media":
                                path, ad, position = ref.key
                                self.assertEqual(raw["ads"][(ad,)]["media_path"].splitlines()[int(position) - 1], path)
                                if path not in sources_by_file:
                                    sources_by_file[path] = sha256((RELEASE / path).read_bytes()).hexdigest()
                                self.assertEqual(ref.sha256, sources_by_file[path])
                            else:
                                if ref.source not in sources_by_file:
                                    sources_by_file[ref.source] = (RELEASE / ref.source).read_text().splitlines()
                                line = sources_by_file[ref.source][int(ref.key[-1]) - 1]
                                if ref.source.endswith(".csv"):
                                    self.assertTrue(line.startswith(req.case_id + ","))
                                    self.assertIn(ref.field, req.raw_values)
                                else:
                                    self.assertIn(f"**{ref.field}**", line)
                self.assertEqual([trace.call_id for trace in run.traces], list(range(1, len(run.traces) + 1)))
        self.assertEqual(counts, Counter(cases=537, deliveries=2110, spend=Decimal("1082927.31"),
                                         PASS=1737, FAIL=225, UNKNOWN=138, calls=537 * len(ToolName) + extra_pages))
        samples = sorted(sum(timings.values(), []))
        median = samples[len(samples)//2] / 1_000_000
        p95 = samples[(len(samples)*95)//100] / 1_000_000
        print(f"\nStructured replay {dict(counts)} in {perf_counter()-step:.2f}s; "
              f"median {median:.3f} ms, p95 {p95:.3f} ms, total {sum(samples)/1e9:.3f}s in tool calls")


class StructuredBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.dataset = Dataset(RELEASE, "test-release")
        self.registry = load_cases(self.dataset, mode=InputMode.SAMPLE)
        self.case = self.registry.case("case_01")

    def test_dispatch_validation_pagination_and_json_contract(self):
        with open_evidence(self.dataset) as reader:
            run = EvidenceTools(self.dataset, reader, self.registry)
            subject = run.bind(self.case)
            failed = (
                ("run - secret token", {}, ErrorCode.UNKNOWN_TOOL),
                (ToolName.REQUEST, {"case_id": "case_02"}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.SNAPSHOTS, {"as_of": "2099-01-01"}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.OWNED, {"limit": True}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.OWNED, {"limit": 33}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.OWNED, {"offset": -1}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.OWNED, {"sql": "secret-store-value"}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.SNAPSHOTS, {"delivery_id": "delivery_999999"}, ErrorCode.OUTSIDE_CASE),
                (ToolName.SNAPSHOTS, {"report_id": "outcome-report_03"}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.COMPARISONS, {"comparison_id": "ab-test_999999"}, ErrorCode.OUTSIDE_CASE),
                (ToolName.CONSTRAINTS, {"rollout_on": "2026-02-31"}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.CONSTRAINTS, {"rollout_on": self.case.request.as_of.isoformat()}, ErrorCode.UNAUTHORIZED_HORIZON),
                (ToolName.CREATIVE, {"ad_id": "../../ads.sqlite"}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.CREATIVE, {"ad_id": "ad_12", "path": "../outside/secret.txt"}, ErrorCode.INVALID_ARGUMENTS),
                (ToolName.CREATIVE, {"ad_id": "ad_999999"}, ErrorCode.OUTSIDE_CASE),
            )
            for name, args, expected in failed:
                result = subject.call(name, args)
                self.assertEqual(result.error.code, expected)
                self.assertFalse(result.sources)
            for error in run.traces:
                self.assertNotIn("secret", error.to_json())
                self.assertNotIn("2099", error.to_json())
                self.assertNotIn("../", error.to_json())
            peer = subject.call(ToolName.PEERS).data.items[0].snapshots.delivery
            self.assertEqual(subject.call(ToolName.OWNED, {"delivery_id": peer.delivery_id}).error.code,
                             ErrorCode.OUTSIDE_CASE)
            one = subject.call(ToolName.OWNED, {"limit": 1})
            two = subject.call(ToolName.OWNED, {"limit": 1, "offset": one.page.next_offset})
            self.assertNotEqual(one.data.items[0].delivery.delivery_id, two.data.items[0].delivery.delivery_id)
            self.assertEqual(set(json.loads(one.to_json())),
                             {"schema_version", "case", "tool", "arguments", "data", "sources", "page", "error"})
            self.assertEqual(one.to_json(), subject.call(ToolName.OWNED, {"limit": 1}).to_json())
            authorized = run.bind(self.case, authorized_rollout_on=self.case.request.as_of)
            self.assertIsNone(authorized.call(ToolName.CONSTRAINTS).data.metadata["rollout_on"])
            self.assertEqual(authorized.call(ToolName.CONSTRAINTS, {
                "rollout_on": self.case.request.as_of.isoformat(),
            }).data.metadata["rollout_on"], self.case.request.as_of)
            with self.assertRaises(ValueError):
                run.bind(self.case, authorized_rollout_on=date(2000, 1, 1))
        exact = Decimal("9.123456789012345678901234567890123456789")
        self.assertEqual(json.loads(exact_json({"amount": exact}), parse_float=Decimal)["amount"], exact)
        for invalid in (float("inf"), Decimal("NaN"), Decimal("Infinity")):
            with self.assertRaises((ValueError, TypeError)):
                exact_json(invalid)

    def test_serialized_trace_replays_against_fresh_sources(self):
        with open_evidence(self.dataset) as reader:
            run = EvidenceTools(self.dataset, reader, self.registry)
            a = run.bind(self.case, authorized_rollout_on=self.case.request.as_of)
            b = run.bind(self.registry.case("case_02"))
            ordered = [
                (a, ToolName.OWNED, {"limit": 2}), (b, ToolName.SNAPSHOTS, {}),
                (a, ToolName.GUARDRAILS, {"scope_id": "scope_110"}),
                (a, ToolName.CREATIVE, {"ad_id": "../secret"}), (b, "unknown tool", None),
                (a, ToolName.COMPARISONS, {"comparison_id": "ab-test_01"}),
                (a, ToolName.CONSTRAINTS, {"rollout_on": self.case.request.as_of.isoformat()}),
                (a, ToolName.SEGMENTS, {"limit": 1}), (a, ToolName.OWNED, {"delivery_id": "delivery_999999"}),
            ]
            responses = [session.call(name, arguments) for session, name, arguments in ordered]
            records = [trace.to_json() for trace in run.traces]
            self.assertEqual([result_digest(r) for r in responses], [t.result_sha256 for t in run.traces])
            self.assertEqual([i for i, r in enumerate(responses) if r.error], [3, 4, 8])
        for mutation in ("none", "result_sha256", "case", "sources", "arguments", "ordering"):
            with self.subTest(mutation=mutation):
                trace_lines = records.copy()
                if mutation != "none":
                    line = json.loads(trace_lines[0])
                    if mutation == "case":
                        line["case"]["as_of"] = "2099-01-01"
                    elif mutation == "sources":
                        line["sources"].pop()
                    elif mutation == "arguments":
                        line["arguments"]["limit"] = 1
                    elif mutation == "ordering":
                        line["call_id"] = 2
                    else:
                        line["result_sha256"] = "0" * 64
                    trace_lines[0] = json.dumps(line)
                with open_evidence(self.dataset) as reader:
                    replay = EvidenceTools(self.dataset, reader, self.registry)
                    arguments = {"authorized_rollouts": {self.case.request.case_id: self.case.request.as_of}}
                    if mutation == "none":
                        self.assertEqual(verify_replay(trace_lines, replay, **arguments), len(records))
                    else:
                        with self.assertRaises(ValueError):
                            verify_replay(trace_lines, replay, **arguments)
