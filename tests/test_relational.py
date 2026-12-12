"""Independent release reconciliation and adversarial case-route fixtures."""

from collections import defaultdict
from contextlib import closing
import csv
from dataclasses import replace
from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.evidence import Database, Dataset, EvidenceError, EvidenceErrorCode, open_evidence
from agent.relational import RelationalEvidenceReader
from agent.requests import InputMode, load_cases
from test_requests import BRIEF, HEADER, SAMPLE_NAME, SCORED_NAME, request_row


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "dataset"


def source_rows(database):
    """Read one official table directly for the independent Python join."""
    file = RELEASE / f"{database}.sqlite"
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(f"SELECT * FROM {database}")]


class ReleaseRelationalTests(unittest.TestCase):
    def test_all_cases_against_independent_source_record_join(self):
        scopes = {row["scope_id"]: row for row in source_rows("case_scopes")}
        ads = {row["ad_id"]: row for row in source_rows("ads")}
        deliveries = source_rows("delivery_report")
        outcomes, secondary = defaultdict(list), defaultdict(list)
        for row in source_rows("outcome_reports"):
            outcomes[row["delivery_id"]].append(row)
        for row in source_rows("secondary_reports"):
            secondary[row["delivery_id"]].append(row)
        client_ids, peer_pairs, peer_reports = set(), 0, 0
        historical_spend = inflated_spend = Decimal(0)
        dataset = Dataset(RELEASE)
        with open_evidence(dataset) as reader:
            for mode, filename, expected_count, expected_spend in (
                (InputMode.SCORED, SCORED_NAME, 1584, Decimal("1048379.31")),
                (InputMode.SAMPLE, SAMPLE_NAME, 526, Decimal("34548.00")),
            ):
                registry = load_cases(dataset, mode=mode)
                retrieval = RelationalEvidenceReader(reader, registry)
                mode_count, mode_spend = 0, Decimal(0)
                with (RELEASE / filename).open(encoding="utf-8", newline="") as csv_input:
                    for request in csv.DictReader(csv_input):
                        case_id = request["case_id"]
                        with self.subTest(case=case_id):
                            case = registry.case(case_id)
                            owned = retrieval.owned(case)
                            peer = retrieval.peers(case)
                            expected_scopes = sorted(key for key, row in scopes.items()
                                                     if row["case_id"] == case_id)
                            self.assertEqual([s.scope_id for s in owned.scopes], expected_scopes)
                            self.assertEqual(peer.comparison_status, "unassessed")
                            self.assertIs(owned.context, case)
                            self.assertIs(peer.context, case)
                            for evidence, source in ((owned, "campaign"), (peer, "peer")):
                                expected = []
                                for delivery in deliveries:
                                    scope = scopes[delivery["scope_id"]]
                                    ad = ads[delivery["ad_id"]]
                                    if delivery["delivery_date"] > request["as_of"]:
                                        continue
                                    if ad["campaign_id"] != request["campaign_id"] or ad["ad_source"] != source:
                                        continue
                                    if scope["case_id"] == (case_id if source == "campaign" else None):
                                        expected.append(delivery)
                                expected.sort(key=lambda d: (d["scope_id"], d["delivery_id"]))
                                self.assertEqual([d.delivery_id for d in evidence.deliveries],
                                                 [d["delivery_id"] for d in expected])
                                expected_ad_ids = sorted({row["ad_id"] for row in expected})
                                self.assertEqual([ad.ad_id for ad in evidence.ads], expected_ad_ids)
                                for ad in evidence.ads:
                                    stored_ad = ads[ad.ad_id]
                                    for field in ("campaign_id", "ad_source", "brand", "ad_copy", "cta", "media_path"):
                                        self.assertEqual(getattr(ad, field), stored_ad[field])
                                for scope in evidence.scopes:
                                    record = scopes[scope.scope_id]
                                    for field in ("case_id", "country", "region", "audience", "platform",
                                                  "channel", "device", "os", "language", "age_band", "eligible"):
                                        self.assertEqual(getattr(scope, field), record[field])
                                    cap = record["max_spend_usd"]
                                    self.assertEqual(scope.max_spend_usd,
                                                     Decimal(str(cap)) if cap is not None else None)
                                expected_subtotal = sum(
                                    (Decimal(str(d["spend_usd"])) for d in expected), Decimal(0)
                                )
                                self.assertEqual(sum((d.spend_usd for d in evidence.deliveries), Decimal(0)),
                                                 expected_subtotal)
                                for observation, row in zip(evidence.deliveries, expected, strict=True):
                                    key = row["delivery_id"]
                                    for field in ("scope_id", "ad_id", "impressions", "clicks",
                                                  "interactions", "video_starts"):
                                        self.assertEqual(getattr(observation, field), row[field])
                                    self.assertEqual(observation.delivery_date.isoformat(), row["delivery_date"])
                                    primary = [r for r in outcomes[key] if r["reported_on"] <= request["as_of"]
                                               and (source == "peer" or (r["event"] == request["success_event"]
                                                                          and r["stage"] == "outcome"))]
                                    guardrail = [r for r in secondary[key] if r["reported_on"] <= request["as_of"]
                                                 and (source == "peer" or r["metric"] == request["secondary_metric"])]
                                    for actual, expected_reports, fields in (
                                        (observation.outcome_candidates, primary,
                                         ("event", "stage", "count", "measurement_definition")),
                                        (observation.secondary_candidates, guardrail,
                                         ("metric", "numerator", "denominator", "window_days")),
                                    ):
                                        expected_reports.sort(key=lambda r: (r["reported_on"], r["report_id"]))
                                        self.assertEqual([item.report_id for item in actual],
                                                         [r["report_id"] for r in expected_reports])
                                        for item, report in zip(actual, expected_reports, strict=True):
                                            self.assertEqual(item.delivery_id, key)
                                            self.assertEqual(item.reported_on.isoformat(), report["reported_on"])
                                            self.assertEqual(item.settles_on, date.fromisoformat(report["settles_on"])
                                                             if report["settles_on"] else None)
                                            for field in fields:
                                                self.assertEqual(getattr(item, field), report[field])

                                    if source == "campaign":
                                        self.assertNotIn(key, client_ids)
                                        client_ids.add(key)
                                        # Reproduce the known unsafe join as an independent regression witness.
                                        inflated_spend += Decimal(str(row["spend_usd"])) * (
                                            max(1, len(primary)) * max(1, len(guardrail))
                                        )
                                    else:
                                        peer_pairs += 1
                                        peer_reports += len(primary) + len(guardrail)
                                if source == "campaign":
                                    mode_count += len(expected)
                                    mode_spend += expected_subtotal
                self.assertEqual((mode_count, mode_spend), (expected_count, expected_spend))
                historical_spend += mode_spend
        self.assertEqual((len(client_ids), historical_spend), (2110, Decimal("1082927.31")))
        self.assertEqual((peer_pairs, peer_reports), (812, 2053))
        self.assertEqual(inflated_spend, Decimal("1143938.89"))


class SyntheticRelationalTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "dataset"
        self.root.mkdir()
        (self.root / "campaign_briefs").mkdir()
        (self.root / "media").mkdir()
        for db in Database:
            shutil.copyfile(RELEASE / f"{db.value}.sqlite", self.root / f"{db.value}.sqlite")
        for table in ("case_scopes", "ads", "delivery_report", "outcome_reports", "secondary_reports"):
            self.mutate(table, f"DELETE FROM {table}")
        for filename, names in ((SCORED_NAME, ("case_A", "case_B", "empty")), (SAMPLE_NAME, ("sample",))):
            with (self.root / filename).open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=HEADER)
                writer.writeheader()
                for name in names:
                    writer.writerow(request_row(case_id=name, secondary_metric="limit_exact",
                                                success_event="success_exact"))
        (self.root / "campaign_briefs" / "nonmatching-filename.md").write_text(BRIEF, encoding="utf-8")
        for scope, case, eligible in (
            ("s1", "case_A", 1), ("s2", "case_A", 0), ("other", "case_B", 1),
            ("peer_scope", None, None), ("peer_wrong_campaign", None, None), ("sample_scope", "sample", 1),
        ):
            self.mutate("case_scopes", """INSERT INTO case_scopes
                (scope_id, case_id, country, audience, platform, channel, language, eligible)
                VALUES (?, ?, 'US', ?, 'Social', 'feed', ?, ?)""",
                (scope, case, scope + " audience", "es" if scope == "s2" else "en", eligible))
        for ad_id, campaign, source in (
            ("owned", "campaign_A", "campaign"), ("peer", "campaign_A", "peer"),
            ("unrelated", "campaign_B", "campaign"), ("unrelated_peer", "campaign_B", "peer"),
        ):
            self.mutate("ads", """INSERT INTO ads (ad_id, campaign_id, ad_source, brand, media_path)
                VALUES (?, ?, ?, 'Brand', 'media/one.jpg' || char(10) || 'media/two.jpg')""",
                (ad_id, campaign, source))
        for delivery, scope, ad_id, day in (
            ("d1", "s1", "owned", "2026-11-28"), ("d2", "s2", "owned", "2026-12-01"),
            ("future", "s1", "owned", "2026-12-02"), ("foreign", "other", "owned", "2026-11-29"),
            ("peer_d", "peer_scope", "peer", "2026-11-28"),
            ("peer_future", "peer_scope", "peer", "2026-12-02"),
            ("unrelated_peer_d", "peer_wrong_campaign", "unrelated_peer", "2026-11-28"),
            ("sample_d", "sample_scope", "owned", "2026-11-28"),
        ):
            self.add_delivery(delivery, scope, ad_id, day)
        for report, delivery, event, stage, count, day, settle in (
            ("older", "d1", "success_exact", "outcome", 8, "2026-11-29", None),
            ("pending", "d1", "success_exact", "outcome", None, "2026-12-01", "2026-12-03"),
            ("later", "d1", "success_exact", "outcome", 12, "2026-12-02", None),
            ("funnel", "d1", "success_exact", "funnel", 99, "2026-11-30", None),
            ("other_event", "d1", "Success_exact", "outcome", 88, "2026-11-30", None),
            ("future_only", "d2", "success_exact", "outcome", 1, "2026-12-02", None),
            ("foreign_outcome", "foreign", "success_exact", "outcome", 77, "2026-12-01", None),
            ("peer_event", "peer_d", "peer_success", "outcome", 3, "2026-12-01", None),
            ("peer_later", "peer_d", "peer_success", "outcome", 4, "2026-12-02", None),
        ):
            self.mutate("outcome_reports", "INSERT INTO outcome_reports VALUES (?, ?, ?, ?, ?, ?, ?, 'definition')",
                        (report, delivery, event, stage, count, day, settle))
        for report, delivery, metric, numerator, day, settle in (
            ("measured_zero", "d1", "limit_exact", 0, "2026-11-29", None),
            ("secondary_pending", "d1", "limit_exact", None, "2026-12-01", "2026-12-02"),
            ("secondary_future", "d1", "limit_exact", 3, "2026-12-02", None),
            ("other_metric", "d1", "Limit_exact", 1, "2026-11-30", None),
            ("peer_metric", "peer_d", "peer_metric", 3, "2026-12-01", None),
        ):
            self.mutate("secondary_reports", "INSERT INTO secondary_reports VALUES (?, ?, ?, ?, 10, 7, ?, ?)",
                        (report, delivery, metric, numerator, day, settle))
        self.dataset = Dataset(self.root)

    def mutate(self, database, sql, params=()):
        with closing(sqlite3.connect(self.root / f"{database}.sqlite")) as db:
            db.execute(sql, params)
            db.commit()

    def add_delivery(self, delivery, scope, ad_id, day):
        self.mutate("delivery_report", """INSERT INTO delivery_report VALUES
                    (?, ?, ?, 100, 10, 5, NULL, 20.10, ?)""", (delivery, scope, day, ad_id))

    def test_equal_spend_and_independent_visible_revisions(self):
        registry = load_cases(self.dataset)
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            evidence = route.owned(registry.case("case_A"))
            self.assertEqual(evidence, route.owned(registry.case("case_A")))
        self.assertEqual([s.scope_id for s in evidence.scopes], ["s1", "s2"])
        self.assertEqual([s.eligible for s in evidence.scopes], [True, False])
        self.assertEqual([s.language for s in evidence.scopes], ["en", "es"])
        self.assertEqual([ad.ad_id for ad in evidence.ads], ["owned"])
        self.assertIn("\n", evidence.ads[0].media_path)
        first, second = evidence.deliveries
        self.assertEqual([first.delivery_id, second.delivery_id], ["d1", "d2"])
        self.assertEqual(first.spend_usd + second.spend_usd, Decimal("40.20"))
        self.assertEqual(first.spend_usd, second.spend_usd)
        self.assertEqual([(r.report_id, r.count) for r in first.outcome_candidates],
                         [("older", 8), ("pending", None)])
        self.assertEqual(first.outcome_candidates[-1].settles_on, date(2026, 12, 3))
        self.assertEqual([(r.report_id, r.numerator, r.denominator) for r in first.secondary_candidates],
                         [("measured_zero", 0, 10), ("secondary_pending", None, 10)])
        self.assertEqual(first.secondary_candidates[-1].window_days, 7)
        self.assertEqual(second.outcome_candidates, ())
        self.assertEqual(second.secondary_candidates, ())
        self.assertIsNone(first.video_starts)

    def test_peer_isolation_and_uncertain_comparability(self):
        registry = load_cases(self.dataset)
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            case = registry.case("case_A")
            peer = route.peers(case)
            self.assertEqual([d.delivery_id for d in route.owned(case).deliveries], ["d1", "d2"])
        self.assertEqual(peer.comparison_status, "unassessed")
        self.assertEqual([ad.ad_source for ad in peer.ads], ["peer"])
        self.assertIsNone(peer.scopes[0].case_id)
        self.assertIsNone(peer.scopes[0].eligible)
        delivery, = peer.deliveries
        self.assertEqual(delivery.delivery_id, "peer_d")
        self.assertEqual([r.event for r in delivery.outcome_candidates], ["peer_success"])
        self.assertEqual([r.metric for r in delivery.secondary_candidates], ["peer_metric"])

    def test_context_cannot_be_replaced_or_imported_from_other_mode(self):
        registry = load_cases(self.dataset)
        samples = load_cases(self.dataset, mode=InputMode.SAMPLE)
        case = registry.case("case_A")
        forged_cases = (
            replace(case, request=replace(case.request, as_of=date(2027, 1, 1))),
            replace(case, request=replace(case.request, campaign_id="campaign_B")),
            samples.case("sample"),
        )
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            for candidate in forged_cases:
                with self.subTest(candidate=candidate.request.case_id), self.assertRaises(EvidenceError) as error:
                    route.owned(candidate)
                self.assertEqual(error.exception.code, EvidenceErrorCode.INVALID_CASE_CONTEXT)
            sample_route = RelationalEvidenceReader(reader, samples)
            self.assertEqual([d.delivery_id for d in sample_route.owned(samples.case("sample")).deliveries],
                             ["sample_d"])

    def test_empty_case_and_reader_failure_are_distinct(self):
        self.mutate("case_scopes", """INSERT INTO case_scopes
            (scope_id, case_id, country, audience, platform, channel, eligible)
            VALUES ('empty_scope', 'empty', 'US', 'cohort', 'Social', 'feed', 0)""")
        registry = load_cases(self.dataset)
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            self.assertEqual([s.scope_id for s in route.scopes(registry.case("empty"))], ["empty_scope"])
            self.assertEqual(route.owned(registry.case("empty")).deliveries, ())
            self.assertEqual([s.scope_id for s in route.scopes(registry.case("case_B"))], ["other"])
        with self.assertRaises(EvidenceError) as failure:
            route.owned(registry.case("case_A"))
        self.assertEqual(failure.exception.code, EvidenceErrorCode.QUERY_FAILED)
        self.mutate("case_scopes", "DELETE FROM case_scopes WHERE scope_id = 'empty_scope'")
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            empty = route.owned(registry.case("empty"))
            self.assertEqual((empty.scopes, empty.ads, empty.deliveries), ((), (), ()))

    def test_owned_route_rejects_missing_cross_campaign_or_peer_ad(self):
        for ad in ("absent", "unrelated", "peer"):
            with self.subTest(ad=ad):
                self.mutate("delivery_report", "UPDATE delivery_report SET ad_id = ? WHERE delivery_id = 'd1'", (ad,))
                registry = load_cases(self.dataset)
                with open_evidence(self.dataset) as reader:
                    route = RelationalEvidenceReader(reader, registry)
                    with self.assertRaises(EvidenceError) as failure:
                        route.owned(registry.case("case_A"))
                    self.assertEqual(failure.exception.code, EvidenceErrorCode.RELATIONAL_INTEGRITY)
                    self.assertEqual(failure.exception.source, "ads.sqlite")

    def test_orphaned_delivery_or_report_is_integrity_error(self):
        registry = load_cases(self.dataset)
        for table, update, restore in (
            ("delivery_report",
             "UPDATE delivery_report SET scope_id = 'missing' WHERE delivery_id = 'd1'",
             "UPDATE delivery_report SET scope_id = 's1' WHERE delivery_id = 'd1'"),
            ("outcome_reports",
             "UPDATE outcome_reports SET delivery_id = 'missing' WHERE report_id = 'older'",
             "UPDATE outcome_reports SET delivery_id = 'd1' WHERE report_id = 'older'"),
            ("secondary_reports",
             "UPDATE secondary_reports SET delivery_id = 'missing' WHERE report_id = 'measured_zero'",
             "UPDATE secondary_reports SET delivery_id = 'd1' WHERE report_id = 'measured_zero'"),
        ):
            with self.subTest(table=table):
                self.mutate(table, update)
                with open_evidence(self.dataset) as reader, self.assertRaises(EvidenceError) as failure:
                    RelationalEvidenceReader(reader, registry)
                self.assertEqual(failure.exception.code, EvidenceErrorCode.RELATIONAL_INTEGRITY)
                self.assertEqual(failure.exception.source, f"{table}.sqlite")
                self.mutate(table, restore)

    def test_duplicate_delivery_contribution_is_rejected(self):
        registry = load_cases(self.dataset)
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            query = reader.query

            def duplicate(sql, parameters=()):
                rows = query(sql, parameters)
                return rows + rows[:1] if rows and "catalog_ad_id" in rows[0].keys() else rows

            with patch.object(reader, "query", side_effect=duplicate), self.assertRaises(EvidenceError) as failure:
                route.owned(registry.case("case_A"))
            self.assertEqual(failure.exception.code, EvidenceErrorCode.RELATIONAL_INTEGRITY)
            self.assertIn("Duplicate", str(failure.exception))

    def test_invalid_linked_scope_dimension_and_report_chronology(self):
        registry = load_cases(self.dataset)
        self.mutate("case_scopes", "UPDATE case_scopes SET audience = '' WHERE scope_id = 's1'")
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            with self.assertRaises(EvidenceError) as failure:
                route.owned(registry.case("case_A"))
            self.assertEqual(failure.exception.source, "case_scopes.sqlite")
        self.mutate("case_scopes", "UPDATE case_scopes SET audience = 'valid' WHERE scope_id = 's1'")
        self.mutate("outcome_reports", "UPDATE outcome_reports SET reported_on = '2026-11-27' WHERE report_id = 'older'")
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            with self.assertRaises(EvidenceError) as failure:
                route.owned(registry.case("case_A"))
            self.assertEqual(failure.exception.source, "outcome_reports.sqlite")

    def test_text_in_an_integer_count_is_an_integrity_error(self):
        self.mutate("outcome_reports", "UPDATE outcome_reports SET count = 'invalid' WHERE report_id = 'older'")
        registry = load_cases(self.dataset)
        with open_evidence(self.dataset) as reader:
            route = RelationalEvidenceReader(reader, registry)
            with self.assertRaises(EvidenceError) as failure:
                route.owned(registry.case("case_A"))
            self.assertEqual(failure.exception.code, EvidenceErrorCode.RELATIONAL_INTEGRITY)
            self.assertEqual(failure.exception.source, "outcome_reports.sqlite")

    def test_isolated_runtime_uses_no_worked_answers_or_analysis_files(self):
        isolated = self.root.parent
        module_root = isolated / "code" / "agent"
        module_root.mkdir(parents=True)
        for filename in ("evidence.py", "requests.py", "relational.py"):
            shutil.copyfile(ROOT / "code" / "agent" / filename, module_root / filename)
        self.assertFalse((isolated / "analysis").exists())
        self.assertFalse((self.root / "sample_output.csv").exists())
        self.assertFalse((self.root / "output.csv").exists())
        completed = subprocess.run(
            [sys.executable, "-c", """
from pathlib import Path
from agent.evidence import Dataset, open_evidence
from agent.requests import load_cases
from agent.relational import RelationalEvidenceReader

dataset = Dataset(Path.cwd() / 'dataset')
registry = load_cases(dataset)
with open_evidence(dataset) as reader:
    route = RelationalEvidenceReader(reader, registry)
    case = registry.case('case_A')
    assert len(route.owned(case).deliveries) == 2
    assert len(route.peers(case).deliveries) == 1
"""],
            cwd=isolated,
            env={**os.environ, "PYTHONPATH": str(module_root.parent), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
