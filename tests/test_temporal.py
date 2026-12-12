"""Point-in-time snapshot checks with an independent release SQL witness."""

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
from agent.relational import (
    AdEvidence, CaseRelationalEvidence, DeliveryEvidence, OutcomeCandidate, PeerEvidence,
    RelationalEvidenceReader, ScopeEvidence, SecondaryCandidate,
)
from agent.requests import InputMode, load_cases
from agent.temporal import (
    Availability, LimitState, SelectionState, Settlement, TemporalPolicy, select_owned, select_peers,
)
from test_requests import BRIEF, HEADER, SCORED_NAME, SAMPLE_NAME, request_row


RELEASE = Path(__file__).resolve().parents[1] / "dataset"
WITNESS = """
WITH owned AS (
    SELECT q.*, d.delivery_id
    FROM requests q JOIN case_scopes.case_scopes s USING (case_id)
    JOIN delivery_report.delivery_report d USING (scope_id)
    JOIN ads.ads a USING (ad_id)
    WHERE d.delivery_date <= q.as_of AND a.campaign_id = q.campaign_id AND a.ad_source = 'campaign'
), peer AS (
    SELECT q.*, d.delivery_id
    FROM requests q JOIN ads.ads a USING (campaign_id)
    JOIN delivery_report.delivery_report d USING (ad_id)
    JOIN case_scopes.case_scopes s USING (scope_id)
    WHERE s.case_id IS NULL AND d.delivery_date <= q.as_of AND a.ad_source = 'peer'
), versions AS (
    SELECT d.case_id, d.delivery_id, 'owned_outcome' AS family, r.event AS label,
           r.reported_on, r.report_id
    FROM owned d JOIN outcome_reports.outcome_reports r USING (delivery_id)
    WHERE r.event = d.success_event AND r.stage = 'outcome' AND r.reported_on <= d.as_of
    UNION ALL
    SELECT d.case_id, d.delivery_id, 'owned_secondary', r.metric, r.reported_on, r.report_id
    FROM owned d JOIN secondary_reports.secondary_reports r USING (delivery_id)
    WHERE r.metric = d.secondary_metric AND r.reported_on <= d.as_of
    UNION ALL
    SELECT d.case_id, d.delivery_id, 'peer_outcome', r.event, r.reported_on, r.report_id
    FROM peer d JOIN outcome_reports.outcome_reports r USING (delivery_id)
    WHERE r.reported_on <= d.as_of
    UNION ALL
    SELECT d.case_id, d.delivery_id, 'peer_secondary', r.metric, r.reported_on, r.report_id
    FROM peer d JOIN secondary_reports.secondary_reports r USING (delivery_id)
    WHERE r.reported_on <= d.as_of
)
SELECT *, DENSE_RANK() OVER (
    PARTITION BY case_id, delivery_id, family, label ORDER BY reported_on DESC
) AS precedence
FROM versions ORDER BY reported_on, report_id
"""


def release_witness():
    groups = defaultdict(list)
    with closing(sqlite3.connect(":memory:", uri=True)) as conn:
        for name in ("ads", "case_scopes", "delivery_report", "outcome_reports", "secondary_reports"):
            uri = (RELEASE / f"{name}.sqlite").as_uri() + "?mode=ro"
            conn.execute(f"ATTACH DATABASE ? AS {name}", (uri,))
        fields = ("case_id", "campaign_id", "as_of", "success_event", "secondary_metric")
        conn.execute("CREATE TABLE requests (case_id, campaign_id, as_of, success_event, secondary_metric)")
        for filename in (SCORED_NAME, SAMPLE_NAME):
            with (RELEASE / filename).open(encoding="utf-8", newline="") as file:
                conn.executemany("INSERT INTO requests VALUES (?, ?, ?, ?, ?)",
                                 (tuple(row[key] for key in fields) for row in csv.DictReader(file)))
        for case, delivery, family, label, day, report_id, rank in conn.execute(WITNESS):
            groups[case, delivery, family, label].append((report_id, rank, day))
    return groups


class ReleaseSnapshotTests(unittest.TestCase):
    def assert_snapshot_matches(self, snapshot, expected, cutoff):
        if not expected:
            self.assertEqual(snapshot.state, SelectionState.MISSING)
            self.assertIsNone(snapshot.selected)
            self.assertEqual(snapshot.superseded_report_ids, ())
            self.assertEqual(snapshot.ambiguous_report_ids, ())
            return
        latest = [key for key, rank, _ in expected if rank == 1]
        superseded = tuple(key for key, rank, _ in expected if rank > 1)
        self.assertEqual(snapshot.superseded_report_ids, superseded)
        if len(latest) == 1:
            self.assertEqual(snapshot.state, SelectionState.SELECTED)
            self.assertEqual(snapshot.selected.report_id, latest[0])
            self.assertLessEqual(snapshot.selected.reported_on, cutoff)
            self.assertEqual(snapshot.selected.reported_on.isoformat(), expected[-1][2])
        else:
            self.assertEqual(snapshot.state, SelectionState.AMBIGUOUS)
            self.assertEqual(snapshot.ambiguous_report_ids, tuple(latest))
            self.assertIsNone(snapshot.selected)

    def test_all_release_snapshots_against_independent_cutoff_sql(self):
        expected = release_witness()
        self.assertEqual(sum(map(len, expected.values())), 2183 + 2064 + 2053)
        ds = Dataset(RELEASE)
        owned_ids = set()
        with open_evidence(ds) as sql:
            for mode, case_count, delivery_count, expected_spend in (
                (InputMode.SCORED, 500, 1584, Decimal("1048379.31")),
                (InputMode.SAMPLE, 37, 526, Decimal("34548.00")),
            ):
                registry = load_cases(ds, mode=mode)
                route = RelationalEvidenceReader(sql, registry)
                self.assertEqual(len(registry), case_count)
                count = 0
                spend = Decimal(0)
                for context in registry:
                    policy = TemporalPolicy(context)
                    case_id = context.request.case_id
                    owned = route.owned(context)
                    peer = route.peers(context)
                    with patch.object(sql, "query", side_effect=AssertionError("unexpected selection query")):
                        selected = select_owned(policy, owned)
                        selected_peers = select_peers(policy, peer)
                    self.assertEqual(selected_peers.comparison_status, "unassessed")
                    self.assertEqual(selected.scopes, owned.scopes)
                    self.assertEqual(selected.ads, owned.ads)
                    for item, original in zip(selected.deliveries, owned.deliveries, strict=True):
                        delivery_id = item.delivery.delivery_id
                        self.assertNotIn(delivery_id, owned_ids)
                        owned_ids.add(delivery_id)
                        self.assertEqual((delivery_id, item.delivery.spend_usd),
                                         (original.delivery_id, original.spend_usd))
                        self.assertFalse(hasattr(item.delivery, "outcome_candidates"))
                        count += 1
                        spend += item.delivery.spend_usd
                        for family, snapshot, label in (
                            ("owned_outcome", item.outcome, context.request.success_event),
                            ("owned_secondary", item.secondary, context.request.secondary_metric),
                        ):
                            self.assert_snapshot_matches(
                                snapshot, expected.pop((case_id, delivery_id, family, label), ()), policy.cutoff
                            )
                    for item, original in zip(selected_peers.deliveries, peer.deliveries, strict=True):
                        delivery_id = item.delivery.delivery_id
                        self.assertEqual(delivery_id, original.delivery_id)
                        for family, selections in (
                            ("peer_outcome", item.outcomes), ("peer_secondary", item.secondary),
                        ):
                            for snapshot in selections:
                                self.assert_snapshot_matches(
                                    snapshot, expected.pop((case_id, delivery_id, family, snapshot.label)),
                                    policy.cutoff,
                                )
                self.assertEqual((count, spend), (delivery_count, expected_spend))
        self.assertEqual(len(owned_ids), 2110)
        self.assertFalse(expected)


def day(number):
    return date(2026, 12, number)


def outcome(report_id, published, value, *, settles=None, label="paid", stage="outcome", definition=None):
    return OutcomeCandidate(report_id, "delivery", label, stage, value, day(published),
                            day(settles) if settles else None, definition)


def secondary(report_id, published, value, *, settles=None, label="reject", window=3, denominator=20):
    return SecondaryCandidate(report_id, "delivery", label, value, denominator, window,
                              day(published), day(settles) if settles else None)


class SyntheticSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        for database in Database:
            (root / f"{database.value}.sqlite").touch()
        (root / "campaign_briefs").mkdir()
        (root / "media").mkdir()
        (root / "campaign_briefs" / "example.md").write_text(BRIEF, encoding="utf-8")
        self.root = root
        self.write_request(10, SAMPLE_NAME)
        self.write_request(10, SCORED_NAME)
        self.dataset = Dataset(root, release_id="fixture-release")
        self.case = load_cases(self.dataset).case("case_A")
        self.policy = TemporalPolicy(self.case)
        self.scope = ScopeEvidence("scope", "case_A", "US", "West", "audience", "Social", "feed",
                                   None, None, "en", None, True, None)
        self.ad = AdEvidence("ad", "campaign_A", "campaign", "Brand", None, None, "")
        self.delivery = DeliveryEvidence("delivery", "scope", "ad", day(3), 100, 10, None, None,
                                         Decimal("12.34"), (), ())

    def write_request(self, cutoff, filename):
        with (self.root / filename).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=HEADER)
            writer.writeheader()
            writer.writerow(request_row(as_of=day(cutoff).isoformat(), decision_deadline=day(20).isoformat(),
                                        success_event="paid", secondary_metric="reject"))

    def packet(self, outcomes=(), metrics=(), *, case=None):
        return CaseRelationalEvidence(
            case or self.case, (self.scope,), (self.ad,),
            (replace(self.delivery, outcome_candidates=outcomes, secondary_candidates=metrics),),
        )

    def select(self, outcomes=(), metrics=()):
        return select_owned(self.policy, self.packet(outcomes, metrics)).deliveries[0]

    def test_cutoffs_downward_upward_revision_and_independent_dates(self):
        outcomes = (
            outcome("older", 5, 8), outcome("lower", 10, 3), outcome("future", 11, 30),
            outcome("wrong_stage", 9, 90, stage="funnel"), outcome("wrong_label", 10, 91, label="Paid"),
        )
        metrics = (secondary("old", 8, 2), secondary("pending", 9, None, settles=12),
                   secondary("expected_future", 11, 0), secondary("wrong_metric", 10, 20, label="Reject"))
        before = self.select(outcomes, metrics)
        self.assertEqual((before.outcome.selected.report_id, before.outcome.selected.count), ("lower", 3))
        self.assertEqual(before.outcome.superseded_report_ids, ("older",))
        self.assertEqual(before.secondary.selected.report_id, "pending")
        self.assertEqual(before.secondary.availability, Availability.PENDING)
        self.assertEqual(before.secondary.selected.reported_on, day(9))
        self.assertEqual(before.secondary.settlement, Settlement.EXPECTED_AFTER_CUTOFF)
        self.assertEqual(before.secondary.superseded_report_ids, ("old",))
        self.assertNotIn("future", repr(before))
        self.assertIsNone(before.secondary.metric_primitives)
        self.write_request(11, SCORED_NAME)
        later_case = load_cases(self.dataset).case("case_A")
        later_policy = TemporalPolicy(later_case)
        after = select_owned(later_policy, self.packet(outcomes, metrics, case=later_case)).deliveries[0]
        self.assertEqual(after.outcome.selected.report_id, "future")
        self.assertEqual(after.outcome.superseded_report_ids, ("older", "lower"))
        self.assertEqual(after.secondary.metric_primitives.numerator, 0)

    def test_missing_zero_and_future_only_evidence(self):
        item = self.select((outcome("unseen", 12, 7),), (secondary("zero", 10, 0),))
        self.assertEqual(item.outcome.state, SelectionState.MISSING)
        self.assertIsNone(item.outcome.selected)
        self.assertEqual(item.outcome.superseded_report_ids, ())
        self.assertNotIn("unseen", repr(item))
        self.assertEqual(item.secondary.availability, Availability.OBSERVED)
        self.assertEqual(item.secondary.metric_primitives.numerator, 0)
        item = self.select((outcome("observed_zero", 10, 0),),
                           (secondary("undefined_rate", 10, 0, denominator=0),))
        self.assertEqual(item.outcome.metric_primitives.count, 0)
        self.assertEqual(item.secondary.availability, Availability.UNUSABLE_DENOMINATOR)
        self.assertIsNone(item.secondary.metric_primitives)

    def test_pending_provisional_partial_and_settled_values_are_distinct(self):
        for candidate, expected in (
            (outcome("pending_by_cutoff", 5, None, settles=8), Availability.PENDING),
            (outcome("unknown", 5, None), Availability.MISSING_VALUE),
            (outcome("provisional_values", 8, 12, settles=11), Availability.PROVISIONAL),
            (outcome("open_reconciliation", 8, 12, definition="Migration reconciliation pending."),
             Availability.PROVISIONAL),
            (outcome("settled_values", 8, 12), Availability.OBSERVED),
        ):
            with self.subTest(candidate=candidate.report_id):
                result = self.select((candidate,)).outcome
                self.assertEqual(result.availability, expected)
                self.assertEqual(result.selected, candidate)
                self.assertEqual(result.metric_primitives is not None, expected is Availability.OBSERVED)
        pending = self.select((outcome("pending_by_cutoff", 5, None, settles=8),)).outcome
        self.assertEqual(pending.settlement, Settlement.EXPECTED_BY_CUTOFF)
        item = self.select(metrics=(secondary("early", 7, 12, window=6),)).secondary
        self.assertEqual(item.window_end, day(9))
        self.assertEqual(item.availability, Availability.PARTIAL_WINDOW)
        self.assertIsNone(item.metric_primitives)
        mature = self.select(metrics=(secondary("at_window_end", 9, 12, window=6),)).secondary
        self.assertEqual(mature.availability, Availability.OBSERVED)
        self.assertEqual(mature.metric_primitives.numerator, 12)

    def test_equal_duplicate_is_idempotent_and_tied_ids_remain_ambiguous(self):
        previous = outcome("preceding", 5, 7)
        duplicate = outcome("same_id", 9, 5)
        selected = self.select((duplicate, previous, duplicate)).outcome
        self.assertEqual(selected.selected.report_id, "same_id")
        self.assertEqual(selected.superseded_report_ids, ("preceding",))
        alternate = outcome("another_id", 9, 4, definition="Different cohort")
        result = self.select((duplicate, alternate, previous))
        self.assertEqual(result, self.select((previous, alternate, duplicate)))
        self.assertEqual(result.outcome.state, SelectionState.AMBIGUOUS)
        self.assertEqual(result.outcome.ambiguous_report_ids, ("another_id", "same_id"))
        self.assertIsNone(result.outcome.selected)
        self.assertIsNone(result.outcome.metric_primitives)
        with self.assertRaisesRegex(EvidenceError, "conflicting source"):
            self.select((duplicate, replace(duplicate, count=6)))

    def test_window_and_definition_changes_are_retained_without_combining_revisions(self):
        result = self.select(
            (outcome("original", 6, 20, definition="Old scope"),
             outcome("correction", 10, 4, definition="Correct cohort")),
            (secondary("short", 7, 3, window=3), secondary("revised", 10, 1, window=7)),
        )
        self.assertTrue(result.outcome.measurement_changed)
        self.assertEqual(result.outcome.selected.measurement_definition, "Correct cohort")
        self.assertTrue(result.secondary.measurement_changed)
        self.assertEqual((result.secondary.selected.window_days, result.secondary.window_end), (7, day(10)))
        self.assertEqual(result.secondary.selected.numerator, 1)
        tie = self.select(metrics=(secondary("short", 10, 2, window=3),
                                   secondary("long", 10, 1, window=7))).secondary
        self.assertEqual(tie.state, SelectionState.AMBIGUOUS)
        conflict = outcome(
            "conflict", 10, 4, definition=(
                "Reporting window 2026-12-01 through 2026-12-09. "
                "Reporting window 2026-12-01 through 2026-12-08."
            ),
        )
        with self.assertRaisesRegex(EvidenceError, "invalid measurement window"):
            self.select((conflict,))

    def test_peer_groups_by_exact_label_and_preserves_partial_definition(self):
        peer_scope = replace(self.scope, case_id=None, eligible=None)
        peer_ad = replace(self.ad, ad_source="peer")
        row = replace(self.delivery, outcome_candidates=(
            outcome("out_one", 9, 6, label="peer_goal", definition="Peer audience"),
            outcome("out_previous", 7, 7, label="peer_goal"),
            outcome("out_other", 9, 13, label="other_event", stage="funnel",
                    definition="Engaged sessions. The final day is a partial export. "
                               "Reporting window 2026-12-03 through 2026-12-09."),
            outcome("unseen_label", 11, 40, label="future_only"),
        ), secondary_candidates=(secondary("own_name", 9, 0), secondary("peer_name", 10, 1, label="peer_metric")))
        peer = PeerEvidence(self.case, (peer_scope,), (peer_ad,), (row,))
        result = select_peers(self.policy, peer)
        self.assertEqual(result.comparison_status, "unassessed")
        self.assertIsNone(result.scopes[0].eligible)
        other, goal = result.deliveries[0].outcomes
        self.assertEqual((other.label, other.availability), ("other_event", Availability.PARTIAL_WINDOW))
        self.assertEqual((other.window_start, other.window_end), (day(3), day(9)))
        self.assertEqual(goal.superseded_report_ids, ("out_previous",))
        self.assertEqual(goal.selected.measurement_definition, "Peer audience")
        self.assertEqual([s.label for s in result.deliveries[0].secondary], ["peer_metric", "reject"])
        self.assertNotIn("unseen_label", repr(result))
        with self.assertRaisesRegex(EvidenceError, "owned evidence"):
            select_owned(self.policy, peer)

    def test_scope_context_and_chronology_fail_closed(self):
        for field, value in (
            ("case_id", "another"), ("campaign_id", "foreign"), ("as_of", day(11)),
        ):
            forged = replace(self.case, request=replace(self.case.request, **{field: value}))
            with self.subTest(field=field), self.assertRaises(EvidenceError) as error:
                select_owned(self.policy, self.packet(case=forged))
            self.assertEqual(error.exception.code, EvidenceErrorCode.INVALID_CASE_CONTEXT)
        sample = load_cases(self.dataset, mode=InputMode.SAMPLE).case("case_A")
        with self.assertRaisesRegex(EvidenceError, "exact case context"):
            select_owned(self.policy, self.packet(case=sample))
        with self.assertRaisesRegex(EvidenceError, "another delivery"):
            self.select((replace(outcome("report", 8, 4), delivery_id="other_delivery"),))
        with self.assertRaisesRegex(EvidenceError, "chronology"):
            self.select((outcome("invalid_time", 2, 4),))
        with self.assertRaisesRegex(EvidenceError, "chronology"):
            self.select((outcome("invalid_settle", 6, None, settles=5),))
        packet = self.packet()
        late = replace(self.delivery, delivery_date=day(11), delivery_id="future_delivery_secret")
        with self.assertRaises(EvidenceError) as future:
            select_owned(self.policy, replace(packet, deliveries=(late,)))
        self.assertNotIn("future_delivery_secret", str(future.exception))

    def test_system_clock_is_irrelevant(self):
        class UnavailableClock(date):
            @classmethod
            def today(cls):
                raise AssertionError("selection read the wall clock")
        outcomes = (outcome("visible", 10, 3), outcome("after_cutoff_before_deadline", 11, 100))
        expected = self.select(outcomes)
        with patch("agent.temporal.date", UnavailableClock):
            self.assertEqual(self.select(outcomes), expected)
            self.assertEqual(self.policy.decision_deadline, day(20))

    def test_extra_catalog_and_reused_report_identity_fail_closed(self):
        packet = self.packet((outcome("shared", 8, 3),))
        extra_ad = replace(self.ad, ad_id="unserved")
        with self.assertRaisesRegex(EvidenceError, "outside its visible deliveries"):
            select_owned(self.policy, replace(packet, ads=(*packet.ads, extra_ad)))
        other = replace(
            self.delivery, delivery_id="other",
            outcome_candidates=(replace(outcome("shared", 8, 3), delivery_id="other"),),
        )
        with self.assertRaisesRegex(EvidenceError, "shared across deliveries"):
            select_owned(self.policy, replace(packet, deliveries=(*packet.deliveries, other)))

    def test_isolated_temporal_module_needs_no_output_or_analysis_files(self):
        modules = self.root / "isolated_code"
        package = modules / "agent"
        package.mkdir(parents=True)
        for name in ("temporal.py", "relational.py", "requests.py", "evidence.py"):
            shutil.copyfile(RELEASE.parent / "code" / "agent" / name, package / name)
        for path in ("analysis", "output.csv", "sample_output.csv"):
            self.assertFalse((self.root / path).exists())
        result = subprocess.run(
            [sys.executable, "-c", """
from pathlib import Path
from agent.evidence import Dataset
from agent.relational import CaseRelationalEvidence
from agent.requests import load_cases
from agent.temporal import TemporalPolicy, select_owned
case = next(iter(load_cases(Dataset(Path.cwd()))))
assert select_owned(TemporalPolicy(case), CaseRelationalEvidence(case, (), (), ())).deliveries == ()
"""],
            cwd=self.root,
            env={**os.environ, "PYTHONPATH": str(modules), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_limit_publication_effectivity_horizon_expiry_and_ties(self):
        timing = self.policy.limit_timing
        current = timing(reported_on=day(10), effective_on=day(9), rollout_on=day(10))
        self.assertEqual((current.state, current.effective_at_cutoff), (LimitState.APPLICABLE, True))
        unpublished = timing(reported_on=day(11), effective_on=day(8), rollout_on=day(15))
        self.assertEqual(unpublished.state, LimitState.UNPUBLISHED)
        self.assertIsNone(unpublished.precedence)
        future = timing(reported_on=day(10), effective_on=day(12), rollout_on=day(10))
        self.assertEqual((future.state, future.effective_at_cutoff), (LimitState.FUTURE_EFFECTIVE, False))
        authorized = timing(reported_on=day(10), effective_on=day(12), rollout_on=day(12), effective_through=day(12))
        self.assertEqual((authorized.state, authorized.precedence), (LimitState.APPLICABLE, (day(12), day(10))))
        self.assertGreater(authorized.precedence, current.precedence)
        self.assertEqual(timing(reported_on=day(10), effective_on=day(12), rollout_on=day(15)).precedence,
                         authorized.precedence)
        self.assertEqual(timing(reported_on=day(9), effective_on=day(8)).state, LimitState.HORIZON_UNRESOLVED)
        self.assertEqual(timing(reported_on=day(10), effective_on=day(8), rollout_on=day(12),
                                effective_through=day(11)).state, LimitState.EXPIRED)
        self.assertEqual(timing(reported_on=day(10), effective_on=day(12), rollout_on=day(12),
                                effective_through=day(11)).state, LimitState.CONFLICTING_DATES)
