"""Source-table witnesses for comparison membership and served media."""

from collections import Counter, defaultdict
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from agent.comparisons import ArmRole, ComparisonReader
from agent.decision import MetricState, calculate_case
from agent.evidence import Dataset, EvidenceError, open_evidence
from agent.constraints import ConstraintReader
from agent.media import AssetStatus, MediaReader, OriginalWindow
from agent.relational import RelationalEvidenceReader
from agent.requests import InputMode, load_cases
from agent.temporal import TemporalPolicy, select_owned, select_peers
from test_relational import RELEASE, source_rows


class ComparisonMediaReleaseTests(unittest.TestCase):
    def test_comparisons_and_media_reconcile_across_release(self):
        deliveries = {r["delivery_id"]: r for r in source_rows("delivery_report")}
        scopes = {r["scope_id"]: r for r in source_rows("case_scopes")}
        ads = {r["ad_id"]: r for r in source_rows("ads")}
        facts = json.loads((RELEASE.parent / "analysis/outputs/creative_analysis.json").read_text())["assets"]
        cases = {r["delivery_id"]: scopes[r["scope_id"]]["case_id"] for r in deliveries.values()}
        assignments, segments = defaultdict(list), defaultdict(list)
        for row in source_rows("ab_tests"):
            assignments[cases[row["delivery_id"]]].append(row)
        for row in source_rows("video_segment_metrics"):
            segments[cases[row["delivery_id"]]].append(row)
        hashes = {path: sha256((RELEASE / path).read_bytes()).hexdigest() for path in facts}
        counts = Counter()
        seen_ads, seen_assets, seen_links = set(), set(), set()
        matched_comparisons = {}
        dataset = Dataset(RELEASE)
        with open_evidence(dataset) as reader:
            for mode in InputMode:
                registry = load_cases(dataset, mode=mode)
                relational = RelationalEvidenceReader(reader, registry)
                comparisons = ComparisonReader(reader, registry)
                media = MediaReader(dataset, reader, registry)
                for case in registry:
                    req = case.request
                    cutoff = req.as_of.isoformat()
                    policy = TemporalPolicy(case)
                    owned = select_owned(policy, relational.owned(case))
                    peers = select_peers(policy, relational.peers(case))
                    counts["cases"] += 1
                    counts["owned_deliveries"] += len(owned.deliveries)
                    by_delivery = {d.delivery.delivery_id: d for d in owned.deliveries}
                    expected = {
                        (r["comparison_id"], r["arm_id"], r["delivery_id"]): r
                        for r in assignments[req.case_id] if r["reported_on"] <= cutoff
                        and deliveries[r["delivery_id"]]["delivery_date"] <= cutoff
                    }
                    actual = comparisons.retrieve(owned)
                    counts["comparisons"] += len(actual)
                    counts["arms"] += sum(len(c.arms) for c in actual)
                    self.assertEqual(set(expected), {a.identity for c in actual for arm in c.arms for a in arm.assignments})
                    for comparison in actual:
                        matched_comparisons[comparison.comparison_id] = comparison
                        for arm in comparison.arms:
                            for assignment, snapshot in zip(arm.assignments, arm.deliveries, strict=True):
                                raw = expected[assignment.identity]
                                self.assertEqual(assignment.reported_on.isoformat(), raw["reported_on"])
                                self.assertEqual((assignment.assignment_method, assignment.changed_element,
                                                  assignment.held_fixed),
                                                 (raw["assignment_method"], raw["changed_element"], raw["held_fixed"]))
                                self.assertEqual(assignment.ad_id, deliveries[assignment.delivery_id]["ad_id"])
                                self.assertEqual(assignment.scope.language, scopes[assignment.scope.scope_id]["language"])
                                self.assertEqual(snapshot, by_delivery[assignment.delivery_id])
                                counts["assignments"] += 1
                            if len(arm.assignments) > 1:
                                counts["multi_arm"] += 1
                                if arm.performance.secondary.coverage.compatibility_source:
                                    counts["pooled"] += 1
                                    self.assertTrue(all("with disjoint subjects" in a.assignment_method
                                                        for a in arm.assignments))
                                else:
                                    self.assertIn("unverified_disjoint_cohorts", arm.issues)
                                    self.assertEqual(arm.performance.secondary.state, MetricState.INCOMPATIBLE)
                        counts["primary_difference"] += comparison.primary_difference is not None
                        counts["secondary_difference"] += comparison.secondary_difference is not None
                    for evidence in (owned, peers):
                        for ad in evidence.ads:
                            exact = media.creative(evidence, ad.ad_id)
                            row = ads[ad.ad_id]
                            self.assertEqual((exact.ad_id, exact.copy, exact.cta, exact.headline),
                                             (row["ad_id"], row["ad_copy"], row["cta"], None))
                            self.assertEqual([a.relative_path for a in exact.assets], row["media_path"].splitlines())
                            self.assertEqual([a.order for a in exact.assets], list(range(1, len(exact.assets) + 1)))
                            if not exact.assets:
                                self.assertEqual(exact.format, "attachment_free")
                            seen_ads.add(ad.ad_id)
                            for asset in exact.assets:
                                seen_assets.add(asset.relative_path)
                                seen_links.add((ad.ad_id, asset.order, asset.relative_path))
                                self.assertEqual(asset.sha256, hashes[asset.relative_path])
                                self.assertIs(asset.status, AssetStatus.AVAILABLE)
                                profile = facts[asset.relative_path]
                                self.assertEqual((asset.width_px, asset.height_px), (profile["width_px"], profile["height_px"]))
                                self.assertEqual(len(asset.observations),
                                                 len(profile["visual"].get("samples_ms", [None])))
                            for delivery in exact.deliveries:
                                self.assertEqual(delivery.scope.language, scopes[delivery.scope.scope_id]["language"])
                    expected_segments = {
                        r["segment_report_id"]: r for r in segments[req.case_id] if r["reported_on"] <= cutoff
                        and deliveries[r["delivery_id"]]["delivery_date"] <= cutoff
                    }
                    actual_segments = media.segments(owned)
                    self.assertEqual(set(expected_segments), {s.report_id for s in actual_segments})
                    counts["segments"] += len(actual_segments)
                    for item in actual_segments:
                        row = expected_segments[item.report_id]
                        self.assertEqual(item.reported_on.isoformat(), row["reported_on"])
                        self.assertEqual((item.original_window.start_ms, item.original_window.end_ms),
                                         (row["segment_start_ms"], row["segment_end_ms"]))
                        self.assertEqual((item.playbacks_at_start, item.playbacks_at_end, item.cta_clicks),
                                         (row["playbacks_at_start"], row["playbacks_at_end"], row["cta_clicks"]))
                        self.assertEqual(item.asset.relative_path, ads[deliveries[row["delivery_id"]]["ad_id"]]["media_path"])
                        self.assertEqual(item.retention_pct.exact, Fraction(100 * row["playbacks_at_end"], row["playbacks_at_start"]))
                        if row["cta_clicks"] is not None:
                            self.assertEqual(item.cta_clicks_per_100_starts.exact,
                                             Fraction(100 * row["cta_clicks"], row["playbacks_at_start"]))
                        if item.original_window.end_ms > item.asset.duration_ms:
                            counts["duration_overruns"] += 1
                            self.assertEqual(item.issue, "published_interval_exceeds_video_duration")
                            self.assertIsNone(item.inspection_window)
                        else:
                            self.assertEqual(item.inspection_window, item.original_window)
        self.assertEqual(counts["cases"], 537)
        self.assertEqual(counts["owned_deliveries"], 2110)
        self.assertEqual(counts["pooled"], 6)
        boston = matched_comparisons["ab-test_01"]
        self.assertEqual(tuple(arm.role for arm in boston.arms), (ArmRole.CONTROL, ArmRole.TREATMENT))
        self.assertEqual(boston.primary_difference.exact_difference.exact, 3)
        self.assertEqual(boston.secondary_difference.exact_difference.exact, -8)
        self.assertIsNone(matched_comparisons["ab-test_596"].primary_difference)
        self.assertIsNone(matched_comparisons["ab-test_596"].secondary_difference)
        self.assertTrue(all(hashes[path] == facts[path]["sha256"] for path in hashes))
        print(f"\nComparison and media replay {dict(counts)}, ads={len(seen_ads)}, paths={len(seen_assets)}, links={len(seen_links)}")

    def test_asset_bounds_and_clearance_stay_with_the_exact_delivery(self):
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset)
        with open_evidence(dataset) as reader:
            relative = RelationalEvidenceReader(reader, registry)
            media = MediaReader(dataset, reader, registry)
            case = registry.case("case_638")
            evidence = select_owned(TemporalPolicy(case), relative.owned(case))
            packet = ConstraintReader(reader, registry).retrieve(evidence, calculate_case(evidence))
            creative = [media.creative(evidence, ad.ad_id, constraints=packet) for ad in evidence.ads]
            self.assertTrue(any("top 76%" in v.text for ad in creative for v in ad.request_conditions))
            other = registry.case("case_639")
            other_evidence = select_owned(TemporalPolicy(other), relative.owned(other))
            other_packet = ConstraintReader(reader, registry).retrieve(other_evidence, calculate_case(other_evidence))
            other_creative = [media.creative(other_evidence, ad.ad_id, constraints=other_packet)
                              for ad in other_evidence.ads]
            self.assertFalse(any("top 76%" in v.text for ad in other_creative for v in ad.request_conditions))
            self.assertTrue(any("must run in full" in v.text for ad in other_creative for v in ad.request_conditions))
            registry = load_cases(dataset, mode=InputMode.SAMPLE)
            relative = RelationalEvidenceReader(reader, registry)
            media = MediaReader(dataset, reader, registry)
            boston = registry.case("case_01")
            evidence = select_owned(TemporalPolicy(boston), relative.owned(boston))
            segment = media.segments(evidence)[0]
            asset = media.inspection_source(evidence, segment.ad_id, 1, window=segment.inspection_window)
            self.assertEqual(asset.relative_path, segment.asset.relative_path)
            for bad in (OriginalWindow(-1, 2), OriginalWindow(4, 4), OriginalWindow(0, 999999)):
                with self.assertRaises(ValueError):
                    media.inspection_source(evidence, segment.ad_id, 1, window=bad)
            with self.assertRaises(EvidenceError):
                media.creative(evidence, segment.ad_id, delivery_id="delivery_99999999")
            with self.assertRaises(EvidenceError):
                media.segments(evidence, delivery_id="delivery_99999999")

    def test_incomplete_and_conflicting_assignment_membership(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "dataset"
            shutil.copytree(RELEASE, root, ignore=shutil.ignore_patterns("media"))
            (root / "media").mkdir()
            dataset = Dataset(root)
            registry = load_cases(dataset, mode=InputMode.SAMPLE)
            case = registry.case("case_01")
            database = root / "ab_tests.sqlite"
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "UPDATE ab_tests SET reported_on='2099-01-01' WHERE comparison_id=? AND arm_id=?",
                    ("ab-test_01", "arm_02"),
                )
            with open_evidence(dataset) as reader:
                packet = RelationalEvidenceReader(reader, registry).owned(case)
                evidence = select_owned(TemporalPolicy(case), packet)
                result, = ComparisonReader(reader, registry).retrieve(evidence, comparison_id="ab-test_01")
                self.assertEqual([arm.arm_id for arm in result.arms], ["arm_01"])
                self.assertIn("expected_two_visible_arms", result.issues)
                self.assertIsNone(result.primary_difference)
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "INSERT INTO ab_tests SELECT comparison_id, 'arm_02', delivery_id, "
                    "assignment_method, changed_element, held_fixed, reported_on "
                    "FROM ab_tests WHERE comparison_id='ab-test_01' AND arm_id='arm_01'"
                )
            with open_evidence(dataset) as reader:
                result, = ComparisonReader(reader, registry).retrieve(evidence, comparison_id="ab-test_01")
                self.assertIn("duplicated_or_conflicting_delivery_assignment", result.issues)
                self.assertIsNone(result.primary_difference)

    def test_missing_changed_and_unsafe_assets_keep_metadata_separate(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "dataset"
            shutil.copytree(RELEASE, root, ignore=shutil.ignore_patterns("media"))
            (root / "media").mkdir()
            dataset = Dataset(root)
            registry = load_cases(dataset, mode=InputMode.SAMPLE)
            with open_evidence(dataset) as reader:
                case = registry.case("case_01")
                evidence = select_owned(TemporalPolicy(case), RelationalEvidenceReader(reader, registry).owned(case))
                ad = next(a for a in evidence.ads if a.media_path)
                media = MediaReader(dataset, reader, registry)
                self.assertEqual(media.creative(evidence, ad.ad_id).assets[0].status, AssetStatus.MISSING)
                unsafe = replace(evidence, ads=(replace(ad, media_path="media/../ads.sqlite"),))
                self.assertEqual(media.creative(unsafe, ad.ad_id).assets[0].issue, "unsafe_path")
                copied = root / ad.media_path
                copied.parent.mkdir(exist_ok=True)
                original = RELEASE / ad.media_path
                copied.write_bytes(original.read_bytes() + b"modified")
                changed = media.creative(evidence, ad.ad_id).assets[0]
                self.assertEqual(changed.issue, "content_hash_mismatch")
                self.assertEqual(changed.observations, ())
