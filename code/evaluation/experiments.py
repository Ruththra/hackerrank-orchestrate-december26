"""Verify test claims against released assignments, records and signed terms."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
import re

from agent.constraint_terms import TermSource, quotes
from agent.experiments import result_deadline
from agent.requests import Objective
from agent.rollout import rollout_date

from .schema import money, string_list, text

_NUMBER = r"(-?\d+(?:\.\d+)?)"
_ARM = re.compile(rf"(arm_\d+) \([^)]*\): primary=([^,;]+), secondary=([^;]+?)(?= over |;|$)")
_UNAPPROVED = re.compile(r"unsigned|provisional|working draft|awaiting approval", re.I)
_EXPIRY = re.compile(r"(?:expires on|effective through|valid through) (\d{4}-\d{2}-\d{2})", re.I)


def _released_quotes(raw):
    horizon = rollout_date(raw.context)
    selected = []
    for key in raw.placements:
        if horizon is None or raw.scopes[key[0]]["eligible"] != 1:
            continue
        limit, conflict = raw.limit(key, horizon)
        if not limit or conflict or _UNAPPROVED.search(limit["reason"]):
            continue
        expiry = _EXPIRY.search(limit["reason"])
        if expiry and date.fromisoformat(expiry[1]) < horizon:
            continue
        selected.extend(quotes(TermSource(limit["limit_id"], limit["reason"])))
    return tuple(selected) or quotes(TermSource(raw.req.case_id, raw.req.question))


def _terms(quote, req, deadline, available):
    cost = quote.total_usd
    if cost is None and quote.media_per_arm_usd is not None:
        if quote.fee_usd is not None or re.search(
            r"of media (?:for each|per) arm|-per-arm minimum", quote.source.text, re.I
        ):
            cost = 2 * quote.media_per_arm_usd + (quote.fee_usd or 0)
    enrollment = None
    if quote.required_per_arm is not None and quote.available_per_arm is not None:
        enrollment = 0 < quote.required_per_arm <= quote.available_per_arm
    start = quote.clearance_not_before
    if quote.start_text:
        try:
            start = date.fromisoformat(quote.start_text)
        except ValueError:
            try:
                start = datetime.strptime(f"{quote.start_text} {req.as_of.year}", "%B %d %Y").date()
            except ValueError:
                pass
    readout, on_time = None, None
    if deadline and enrollment is False:
        on_time = False
    if deadline and start and enrollment and quote.throughput_per_arm_per_day and quote.review_days is not None:
        first = max(start, req.as_of, quote.clearance_not_before or req.as_of)
        duration = -(-quote.required_per_arm // quote.throughput_per_arm_per_day)
        readout = first + timedelta(days=duration + quote.review_days)
        on_time = readout <= deadline
    result = {"estimated_cost_usd": cost, "available_for_test_usd": available,
              "fits_budget": None if cost is None else cost <= available}
    if deadline:
        result["fits_deadline"] = on_time
    if readout:
        result["settles_on"] = readout.isoformat()
    if quote.required_per_arm is not None:
        result["required_per_arm"] = quote.required_per_arm
        result["available_per_arm"] = quote.available_per_arm
    return result, enrollment


def _verify_proposal(item, raw, plan, proposals, note):
    if item.get("comparison_id") is not None or not text(item.get("decision_rule")):
        note("Reasoning", "invalid_test_design", "Future tests require an unidentified comparison and a switch rule.")
    if "should the draft-to-publish step appear before the high-level benefit" in raw.req.question.casefold():
        variation = item.get("varied", [])
        if len(variation) != 1 or not all(word in variation[0].casefold()
                                          for word in ("draft-to-publish", "before", "high-level benefit")):
            note("Reasoning", "wrong_requested_trial_change", "The proposed trial must isolate the requested sequence change.")
    residual = plan["unallocated_budget_usd"]
    deadline = result_deadline(raw.req)
    if "fits_deadline" in item and (not deadline or item["fits_deadline"] not in (True, False, None)
                                    or type(item["fits_deadline"]) not in (bool, type(None))):
        note("Reasoning", "invalid_deadline_claim", "Report a boolean or unknown result against an explicit deadline.")
    if "available_for_test_usd" in item and (
        not money(item["available_for_test_usd"]) or item["available_for_test_usd"] != residual
    ):
        note("Decision", "trial_spent_rollout_budget", "Trial availability differs from the rollout-only residual.")
    if "estimated_cost_usd" in item and item["estimated_cost_usd"] is not None and (
        not money(item["estimated_cost_usd"]) or item.get("fits_budget") is not (item["estimated_cost_usd"] <= residual)
    ):
        note("Reasoning", "invalid_trial_budget_flag", "Trial cost and residual contradict the feasibility flag.")
    if not proposals:
        if item.get("estimated_cost_usd") is not None or item.get("fits_deadline") is not None:
            note("Reasoning", "unsigned_trial_feasibility", "A priced or date-certain claim has no signed terms.", "review")
        return
    terms = [_terms(q, raw.req, deadline, residual) for q in proposals]

    def pair_matches(pair):
        expected, enrollment = pair
        for key, value in expected.items():
            if key not in item and key in ("required_per_arm", "available_per_arm", "settles_on"):
                continue
            actual = item.get(key)
            if isinstance(value, bool):
                if actual is not value:
                    return False
            elif actual != value or isinstance(actual, bool):
                return False
            if value is not None and key not in item:
                return False
        return "fits_enrollment" not in item or item["fits_enrollment"] is enrollment

    if not any(map(pair_matches, terms)):
        note("Reasoning", "trial_terms_not_reproduced",
             "Both arms, fees, enrollment, budget or reporting timing differ from the selected released terms.")
    else:
        feasible = [expected for expected, enrollment in terms if expected["fits_budget"] is True
                    and ("fits_deadline" not in expected or expected["fits_deadline"] is True)
                    and enrollment is not False]
        if feasible:
            best = max(feasible, key=lambda values: (values.get("required_per_arm", 0), -values["estimated_cost_usd"]))
            if not any(pair_matches(pair) and pair[0] == best for pair in terms):
                note("Decision", "feasible_trial_option_omitted",
                     "The selected trial omits the largest feasible enrollment or the lower cost at equal enrollment.")
        if any("required_per_arm" in expected for expected, _ in terms) and (
            "required_per_arm" not in item or "available_per_arm" not in item
        ):
            note("Reasoning", "trial_enrollment_missing", "Required and available eligible enrollment should be disclosed.",
                 "review")


def verify_comparisons(raw, plan, refs, note):
    proposals = _released_quotes(raw)
    analyzed = set()
    proposed = False
    for item in plan["comparisons_json"]:
        arms = item.get("arms")
        if not string_list(arms) or len(set(arms)) != 2 or len(arms) != 2 or any(
            not string_list(item.get(key)) for key in ("varied", "held_fixed")
        ):
            note("Reasoning", "invalid_comparison_design", "A comparison needs two distinct arms, changes and controls.")
            continue
        status = item.get("status")
        if status == "proposed":
            proposed = True
            _verify_proposal(item, raw, plan, proposals, note)
            continue
        identifier, finding = item.get("comparison_id"), item.get("finding")
        if status != "analyzed" or not text(identifier) or not text(finding) or identifier in analyzed:
            note("Reasoning", "invalid_analyzed_comparison", "Invalid status, missing result or duplicate comparison.")
            continue
        analyzed.add(identifier)
        assignments = raw.comparisons.get(identifier, ())
        if identifier not in refs or {row["arm_id"] for row in assignments} != set(arms):
            note("Evidence", "comparison_binding", "Comparison, citation or arms do not match cutoff-visible assignments.")
            continue
        deliveries = defaultdict(list)
        for row in assignments:
            deliveries[row["arm_id"]].append(raw.deliveries[row["delivery_id"]])
        explicit = {arm: (primary, secondary) for arm, primary, secondary in _ARM.findall(finding)}
        pooling_proven = all(
            "independent post-flight roster reconciliation" in row["assignment_method"].casefold()
            and "disjoint subjects" in row["assignment_method"].casefold()
            and "distinct eligible keys across the entire experiment" in row["assignment_method"].casefold()
            for row in assignments
        )
        for arm, records in deliveries.items():
            count, spend, rate, _ = raw.primitives(records)
            pooled = len(records) == 1 or (
                pooling_proven and len({d["delivery_id"] for d in records}) == len(records)
                and len({d["ad_id"] for d in records}) == 1
                and len({tuple(d[x] for x in ("region", "country", "audience", "language", "platform", "channel"))
                         for d in records}) == 1
            )
            if not pooled:
                count, spend, rate = None, None, None
            if len(records) > 1 and any(d["delivery_id"] not in finding for d in records):
                note("Reasoning", "pooled_arm_deliveries_missing", f"{arm} omits a delivery in the pooled arm.")
            if not explicit:
                if not pooled:
                    note("Reasoning", "unverified_arm_pooling", f"{arm} needs explicit withholding of pooled results.",
                         "review")
                continue
            if arm not in explicit:
                note("Reasoning", "comparison_arm_result_missing", f"{arm} is missing from the finding.")
                continue
            primary, secondary = explicit[arm]
            primary_value = re.match(_NUMBER, primary)
            secondary_value = re.match(_NUMBER + r"% \((PASS|FAIL)\)", secondary)
            req = raw.req
            truth = count if req.objective == Objective.MAX_CONFIRMED_OUTCOMES else None
            if req.objective == Objective.COST_PER_OUTCOME and count:
                truth = Fraction(spend) / count
            if not pooled and (primary_value or secondary_value):
                note("Reasoning", "unsupported_arm_pooling", f"{arm} aggregates unverified overlapping deliveries.")
            if pooled and count is None and primary_value:
                note("Reasoning", "comparison_unsettled_primary", f"{arm} claims a value without settled inputs.")
            if truth is not None and (not primary_value or Decimal(primary_value[1]) != Decimal(
                round(Fraction(truth) * 100)) / 100):
                note("Reasoning", "comparison_primary_mismatch", f"{arm} primary value differs from raw records.")
            if rate is not None and not secondary_value:
                note("Reasoning", "comparison_secondary_missing", f"{arm} omits a settled result or limit verdict.")
            if rate is not None and secondary_value:
                passed = rate <= req.secondary_limit_pct if req.secondary_operator == "<=" else rate >= req.secondary_limit_pct
                if (Decimal(secondary_value[1]) != Decimal(round(rate * 100)) / 100
                        or (secondary_value[2] == "PASS") != passed):
                    note("Reasoning", "comparison_secondary_mismatch", f"{arm} secondary value or limit flag is incorrect.")
            if rate is None and secondary_value:
                note("Reasoning", "comparison_unsettled_secondary", f"{arm} claims a settled rate without settled inputs.")
        if re.search(r"\b(?:proves? that|caused|solely due to)\b", finding, re.I) and (
            len(item["varied"]) != 1 or not all("random" in row["assignment_method"].casefold() for row in assignments)
        ):
            note("Reasoning", "unsupported_causal_claim", "The released comparison does not isolate the asserted cause.")
    if proposals and not proposed:
        deadline = result_deadline(raw.req)
        terms = [_terms(q, raw.req, deadline, plan["unallocated_budget_usd"]) for q in proposals]
        impossible = all(expected["fits_budget"] is False or expected.get("fits_deadline") is False
                         or enrolled is False for expected, enrolled in terms)
        if not impossible:
            note("Reasoning", "priced_trial_design_unverified",
                 "A released trial option is not conclusively blocked and no grounded two-arm plan was present.", "review")
        else:
            rationale = plan["rationale"].casefold()
            for expected, _ in terms:
                cost = expected["estimated_cost_usd"]
                cost_disclosed = cost is None or any(Decimal(value) == cost for value in re.findall(
                    r"costs? \$(\d+(?:\.\d+)?)", rationale))
                blocked = ("cannot meet the result deadline" in rationale or "exceeds" in rationale
                           or "insufficient" in rationale)
                if not cost_disclosed or not blocked:
                    note("Reasoning", "blocked_trial_explanation_unverified",
                         "The infeasible signed trial needs a cited cost and a reason for withholding.", "review")
                    break
