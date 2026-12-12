"""Independent release joins and temporal contract cases."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import re
import unittest

from agent.constraints import ConstraintReader, Eligibility, LimitResolution, select_limit, _eligibility, _version
from agent.constraint_terms import TermSource
from agent.decision import MetricState, calculate_case
from agent.evidence import Dataset, EvidenceError, open_evidence
from agent.finances import FinancialBasis
from agent.relational import RelationalEvidenceReader, ScopeEvidence
from agent.requests import InputMode, load_cases
from agent.temporal import LimitState, TemporalPolicy, select_owned, select_peers

from test_decision import RELEASE
from test_relational import source_rows


class ConstraintReleaseTests(unittest.TestCase):
    def test_all_release_constraints_against_independent_sources(self):
        raw_ads = {r["ad_id"]: r for r in source_rows("ads")}
        raw_scopes = {r["scope_id"]: r for r in source_rows("case_scopes")}
        rows_by_case = defaultdict(list)
        for row in source_rows("ad_limits"):
            rows_by_case[raw_scopes[row["scope_id"]]["case_id"]].append(row)
        totals, verdicts, eligibility = Counter(), Counter(), Counter()
        reservation_cases, contextual_cases = set(), set()
        expected_shared_cases = set()
        quotes_by_case = {}
        portfolios = {}
        with open_evidence(dataset := Dataset(RELEASE)) as reader:
            for mode in InputMode:
                registry = load_cases(dataset, mode=mode)
                relative = RelationalEvidenceReader(reader, registry)
                constraints = ConstraintReader(reader, registry)
                for case in registry:
                    req = case.request
                    cutoff = req.as_of.isoformat()
                    evidence = select_owned(TemporalPolicy(case), relative.owned(case))
                    metrics = calculate_case(evidence)
                    default = constraints.retrieve(evidence, metrics)
                    packet = constraints.retrieve(evidence, metrics, rollout_on=req.as_of)
                    totals["cases"] += 1
                    totals["deliveries"] += len(evidence.deliveries)
                    totals["spend"] += metrics.historical_spend_usd
                    self.assertEqual(packet.remaining_budget_usd, Decimal(req.raw_values["budget_usd"]))
                    self.assertEqual(packet.testing_allowance_usd, case.requirements.testing_allowance_usd)
                    self.assertIsNone(default.rollout_on)
                    self.assertEqual(default.scopes, packet.scopes)
                    historical = {(r.delivery.scope_id, r.delivery.ad_id) for r in evidence.deliveries}
                    expected = defaultdict(list)
                    for row in rows_by_case[req.case_id]:
                        ad = raw_ads[row["ad_id"]]
                        if ad["campaign_id"] != req.campaign_id or ad["ad_source"] != "campaign":
                            continue
                        self.assertEqual(raw_scopes[row["scope_id"]]["eligible"], 1)
                        totals["versions"] += 1
                        if row["reported_on"] > cutoff:
                            totals["unpublished"] += 1
                            continue
                        expected[row["scope_id"], row["ad_id"]].append(row)
                        totals["applicable" if row["effective_on"] <= cutoff else "future"] += 1
                    self.assertEqual({(p.scope.scope_id, p.ad_id) for p in packet.placements},
                                     set(expected) | historical)
                    for item, undated in zip(packet.placements, default.placements, strict=True):
                        key = item.scope.scope_id, item.ad_id
                        detail = raw_scopes[key[0]]
                        with self.subTest(case=req.case_id, key=key):
                            self.assertEqual((item.case_id, detail["case_id"], raw_ads[item.ad_id]["ad_source"]),
                                             (req.case_id, req.case_id, "campaign"))
                            self.assertEqual(item.scope.eligible, bool(detail["eligible"]))
                            if detail["max_spend_usd"] is None:
                                self.assertIsNone(item.scope.max_spend_usd)
                            else:
                                self.assertEqual(item.scope.max_spend_usd, Decimal(str(detail["max_spend_usd"])))
                            source = {row["limit_id"]: row for row in expected[key]}
                            self.assertEqual(set(source), {v.source.source_id for v in item.ad_limit.versions})
                            futures = {r["limit_id"] for r in source.values() if r["effective_on"] > cutoff}
                            self.assertEqual(futures, {
                                v.source.source_id for v in item.ad_limit.future_effective
                            })
                            self.assertEqual(futures, {
                                v.source.source_id for v in undated.ad_limit.future_at_cutoff
                            })
                            self.assertIsNone(undated.ad_limit.selected)
                            eligible_rows = [r for r in source.values() if r["effective_on"] <= cutoff]
                            latest = max(eligible_rows, key=lambda r: (r["effective_on"], r["reported_on"]),
                                         default=None)
                            if latest is None:
                                self.assertIsNone(item.ad_limit.selected)
                            else:
                                self.assertEqual(item.ad_limit.selected.source.source_id, latest["limit_id"])
                                if latest["max_spend_usd"] == 0 or latest["remaining_capacity"] == 0:
                                    self.assertIs(item.eligibility, Eligibility.INELIGIBLE)
                            for v in item.ad_limit.versions:
                                raw = source[v.source.source_id]
                                amount = raw["max_spend_usd"]
                                self.assertEqual(v.max_spend_usd, Decimal(str(amount)) if amount is not None else None)
                                self.assertEqual(v.source.text, raw["reason"])
                                self.assertEqual(v.reported_on.isoformat(), raw["reported_on"])
                                self.assertEqual(v.effective_on.isoformat(), raw["effective_on"])
                                if raw["remaining_capacity"] is None:
                                    self.assertIsNone(v.capacity)
                                else:
                                    totals["stated_capacity"] += 1
                                    self.assertEqual(v.capacity.remaining, raw["remaining_capacity"])
                                    self.assertIsNone(v.capacity.unit)
                            signed = [row for row in source.values() if "Use these terms for this reservation only." in row["reason"]]
                            self.assertEqual({row["limit_id"] for row in signed},
                                             {q.terms.source_id for q in item.reservations})
                            for quote in item.reservations:
                                raw = source[quote.terms.source_id]
                                price, value = re.findall(r"\$([\d.]+)(?=\s)", raw["reason"])
                                self.assertEqual((quote.terms.reservation_price, quote.terms.unit_value),
                                                 (Decimal(price), Decimal(value)))
                                self.assertEqual(quote.terms.incentive, req.incentive_cost_usd)
                                self.assertEqual(quote.terms.basis, FinancialBasis.RESERVATION_ONLY)
                                self.assertEqual((quote.terms.case_id, quote.terms.ad_id), (req.case_id, key[1]))
                                self.assertEqual(quote.terms.source_text, raw["reason"])
                                self.assertTrue(quote.selected_for_rollout)
                                self.assertTrue(quote.exclusive_group)
                                self.assertEqual(item.historical.primary.state, MetricState.UNRESOLVED_FINANCIAL)
                                self.assertEqual(item.historical.financial.reason, "reservation_only")
                                totals["reservations"] += 1
                                reservation_cases.add(req.case_id)
                            if item.historical and (term := item.historical.financial.terms) and (
                                term.basis is FinancialBasis.NET_OF_OFFER_CREDITS
                            ):
                                contextual_cases.add(req.case_id)
                                self.assertIn(term.source_text, req.question)
                                self.assertEqual(term.ad_id, key[1])
                                totals["contextual"] += 1
                            if item.validation:
                                minimum = item.validation.minimum_outcomes
                                if minimum:
                                    self.assertIn(minimum.required, [
                                        requirement.minimum_outcomes for requirement in packet.restrictions
                                    ])
                                verdicts[mode.value, item.validation.secondary.verdict.value] += 1
                            eligibility[mode.value, "cutoff", item.eligibility.value] += 1
                            eligibility[mode.value, "unspecified", undated.eligibility.value] += 1
                            totals["fixed_bookings"] += len(item.fixed_bookings)
                    if "shared cap covers" in req.question:
                        expected_shared_cases.add(req.case_id)
                        self.assertEqual(len(packet.shared_caps), 1)
                        shared = packet.shared_caps[0]
                        ids = set(re.findall(r"ad_\d+", req.question.split("shared cap covers")[1].split(".")[0]))
                        self.assertEqual(ids, {ad_id for _, ad_id in shared.members})
                        dates = re.findall(r"(\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+)", req.question)
                        visible = {day: Decimal(amount) for day, amount in dates if day <= cutoff}
                        self.assertEqual(visible, {v.reported_on.isoformat(): v.max_spend_usd for v in shared.limit.versions})
                        self.assertEqual(shared.limit.selected.max_spend_usd, visible[max(visible)])
                        self.assertTrue(any(term.kind == "test_approval" for term in packet.restrictions))
                    else:
                        self.assertEqual(packet.shared_caps, ())
                    if packet.portfolio:
                        portfolios[req.case_id] = packet.portfolio.local_market_limit_pct
                        self.assertEqual(packet.portfolio.portfolio_limit_pct, 10)
                        self.assertEqual([o.name for o in packet.fixed_options], ["Seattle", "Boston", "bundle"])
                        seattle, boston, bundle = packet.fixed_options
                        self.assertEqual(seattle.overlaps, ("bundle",))
                        self.assertEqual(boston.overlaps, ("bundle",))
                        self.assertEqual(bundle.overlaps, ("Seattle", "Boston"))
                        self.assertEqual([(l.spend_usd, l.qualifying_outcomes, l.secondary_numerator,
                                           l.secondary_denominator) for l in bundle.legs],
                                         [(42, 10, 1, 12), (58, 7, 1, 18)])
                    if packet.testing_quotes:
                        quotes_by_case[req.case_id] = [quote.ingredients for quote in packet.testing_quotes]
        self.assertEqual(totals, Counter(cases=537, deliveries=2110, spend=Decimal("1082927.31"), versions=792,
                                         applicable=608, future=68, unpublished=116, stated_capacity=18,
                                         reservations=20, contextual=12, fixed_bookings=20))
        self.assertEqual(len(reservation_cases), 10)
        self.assertEqual(len(contextual_cases), 6)
        self.assertEqual(len(expected_shared_cases), 18)
        self.assertEqual(portfolios, {"case_293": None, "case_442": Decimal(12)})
        self.assertEqual((quotes_by_case["case_636"][0].media_per_arm_usd,
                          quotes_by_case["case_637"][0].media_per_arm_usd), (25, 25))
        slot_shapes = {(q.media_per_arm_usd, q.fee_usd, q.required_per_arm, q.available_per_arm,
                        q.throughput_per_arm_per_day, q.review_days)
                       for quotes in quotes_by_case.values() for q in quotes}
        self.assertIn((22, 6, 15, 34, 18, 2), slot_shapes)
        self.assertIn((23, 0, 19, 24, 21, 2), slot_shapes)
        self.assertTrue({(22, 16, 13, 16), (22, 16, 17, 16), (28, 24, 30, 12)} <= {
            (q.total_usd, q.required_per_arm, q.available_per_arm, q.throughput_per_arm_per_day)
            for quotes in quotes_by_case.values() for q in quotes
        })
        print(f"\nConstraint replay {dict(totals)}\nMeasured verdicts {dict(verdicts)}\nEligibility {dict(eligibility)}")

    def test_wrong_registry_and_peer_evidence_are_rejected(self):
        dataset = Dataset(RELEASE)
        scored, sample = load_cases(dataset), load_cases(dataset, mode=InputMode.SAMPLE)
        case = next(iter(sample))
        with open_evidence(dataset) as reader:
            relative = RelationalEvidenceReader(reader, sample)
            policy = TemporalPolicy(case)
            packet = select_owned(policy, relative.owned(case))
            metrics = calculate_case(packet)
            with self.assertRaises(EvidenceError):
                ConstraintReader(reader, scored).retrieve(packet, metrics)
            with self.assertRaises(EvidenceError):
                ConstraintReader(reader, sample).retrieve(select_peers(policy, relative.peers(case)), metrics)
            with self.assertRaises(ValueError):
                ConstraintReader(reader, sample).retrieve(packet, metrics, rollout_on="tomorrow")


class LimitSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = next(iter(load_cases(Dataset(RELEASE))))
        cls.policy = TemporalPolicy(cls.case)
        cls.day = cls.policy.cutoff

    def version(self, name, amount, effective=0, reported=0, *, horizon=0, text="", capacity=None):
        effective = self.day + timedelta(days=effective)
        reported = self.day + timedelta(days=reported)
        horizon = self.day + timedelta(days=horizon) if horizon is not None else None
        return _version(
            self.policy, horizon, TermSource(name, text, reported, effective),
            Decimal(amount) if amount is not None else None, capacity, reported, effective,
        )

    def test_inclusive_precedence_future_and_same_rank_conflict(self):
        newer_publication = self.version("old_revision", 40, effective=-2, reported=0)
        older_publication = self.version("current", 0, effective=0, reported=-1)
        unpublished = self.version("unpublished", 80, reported=1)
        future = self.version("future", 50, effective=1)
        selection = select_limit((future, newer_publication, unpublished, older_publication), self.day)
        self.assertEqual(selection.selected, older_publication)
        self.assertEqual(selection.future_effective, (future,))
        self.assertNotIn(unpublished, selection.versions)
        self.assertEqual(select_limit((future,), self.day).resolution, LimitResolution.FUTURE_ONLY)
        self.assertEqual(select_limit((), self.day).resolution, LimitResolution.ABSENT)
        tied = self.version("different", 1, effective=0, reported=-1)
        selection = select_limit((older_publication, tied), self.day)
        self.assertEqual(selection.resolution, LimitResolution.CONFLICT)
        self.assertIsNone(selection.selected)
        self.assertEqual(selection.precedence_sources, ("current", "different"))
        same = replace(older_publication, source=replace(older_publication.source, source_id="same"))
        self.assertEqual(select_limit((same, older_publication), self.day).selected, older_publication)

    def test_capacity_units_expiry_and_explicit_horizon(self):
        current = self.version("current", None, text=f"Valid through {self.day}. Capacity of 12 qualifying outcomes.",
                               capacity=12)
        self.assertEqual((current.capacity.remaining, current.capacity.unit), (12, "qualifying outcomes"))
        self.assertIsNone(current.max_spend_usd)
        self.assertEqual(current.timing.state, LimitState.APPLICABLE)
        expired = self.version("current", None, horizon=1, text=f"Valid through {self.day}.")
        old = self.version("older", 100, effective=-2, horizon=1)
        self.assertEqual(select_limit((expired, old), self.day + timedelta(days=1)).resolution,
                         LimitResolution.EXPIRED)
        undated = self.version("current", 0, horizon=None)
        self.assertEqual(select_limit((undated,), None).resolution, LimitResolution.HORIZON_UNRESOLVED)
        self.assertIsNone(select_limit((undated,), None).selected)
        invalid = self.version("bad", 10, text=f"Expires on {self.day - timedelta(days=1)}.")
        self.assertEqual(select_limit((invalid,), self.day).resolution, LimitResolution.CONFLICT)

    def test_eligibility_distinguishes_zero_absent_closed_and_verified_capacity(self):
        scope = ScopeEvidence(
            "sc", self.case.request.case_id, "US", None, "audience", "media", "feed", None, None,
            None, None, True, None,
        )

        def evaluate(*versions, scope=scope):
            return _eligibility(self.case, scope, select_limit(versions, self.day), (), ())

        self.assertEqual(evaluate(), (Eligibility.UNRESOLVED, ("spend_ceiling_missing",)))
        self.assertEqual(evaluate(self.version("sold", 40, text="Inventory is exhausted.")),
                         (Eligibility.INELIGIBLE, ("inventory_closed",)))
        self.assertEqual(evaluate(self.version("zero", 40, capacity=0)),
                         (Eligibility.INELIGIBLE, ("capacity_exhausted",)))
        self.assertEqual(evaluate(self.version("unknown", 40, capacity=12)),
                         (Eligibility.UNRESOLVED, ("capacity_unit_unknown",)))
        self.assertEqual(evaluate(self.version("verified", 40, text="Capacity of 12 units.", capacity=12)),
                         (Eligibility.ELIGIBLE, ("scope_approved_and_spend_ceiling_known",)))
        self.assertEqual(evaluate(scope=replace(scope, max_spend_usd=Decimal(0))),
                         (Eligibility.INELIGIBLE, ("scope_cap_zero",)))
