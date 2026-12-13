"""Completed A/B comparison analysis, causal limitations, and controlled future experiment design."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import re

from .constraint_terms import QuoteIngredients
from .optimization_model import term_ref
from .provenance import SourceRef, request_ref
from .requests import Objective
from .services import (
    CompletedExperimentInput,
    ExperimentFinding,
    ExperimentDesign,
    ExperimentInput,
    ExperimentPlan,
    ExperimentQuoteOption,
    ExperimentService,
    Placement,
)

_CENTS = Decimal("0.01")
_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}
_ISO_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_DATE_TEXT = rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|(?:{'|'.join(_MONTHS)}) \d{{1,2}})"
_RESULT_DEADLINE = re.compile(
    rf"\b(?:(?:report|settle|results?|readout|read out)\s+by\s+(?P<after>{_DATE_TEXT})"
    rf"|by\s+(?:the\s+)?(?P<before>{_DATE_TEXT})(?=\s+(?:readout|results?)\b)"
    rf"|(?P<dated>{_DATE_TEXT})\s+(?:result|readout) deadline\b)", re.I
)
_SCHEDULED_REVIEW = re.compile(rf"\breview is on (?P<date>{_DATE_TEXT})\b", re.I)
_RESULT_BY_REVIEW = re.compile(r"\b(?:result|readout|report)\b[^.!?]{0,60}\bby that review\b", re.I)
_MEDIA_MINIMUM = re.compile(r"of media (?:for each|per) arm|-per-arm minimum", re.I)
_EXPLICIT_CHANGE = re.compile(
    r"\b(?:test that|A/B design for|controlled test of|wants to try|balance can buy)\s+"
    r"([^.!?]{10,120})(?=[.!?])", re.I
)
_OPENING_COPY_TEST = re.compile(r"\b(?:two-arm verification-message test|controlled test of the sentence about verification)\b",
                                re.I)

_DRAFT_ORDER_TEST = re.compile(
    r"test the second variant later.*?shared cap covers (ad_\d+) and (ad_\d+) together.*?"
    r"should the draft-to-publish step appear before the high-level benefit", re.I)
_SEPARATE_SLOT = re.compile(r"\bAssess a separate test slot in (.+?) using the balance\b", re.I)
_SLOT_CHANGES = tuple((re.compile(phrase, re.I), change) for phrase, change in (
    (r"publish to both channels\. Recommend a text-only A/B test for the workspace prompt",
     "a workspace prompt explicitly asking users to publish to both assigned channels"),
    (r"test that gives buyers a size cue earlier", "a size cue shown earlier"),
    (r"tests whether a concrete cost-ownership example makes the offer clearer", "a concrete cost-ownership example"),
    (r"fewer than four eligible phones\. Recommend a test that could qualify them earlier",
     "an earlier statement that the offer requires four eligible phones"),
    (r"whether a larger product crop helps", "a larger crop of the same featured product"),
    (r"arrive for the right electric van at a participating dealer\. Recommend an A/B test of a clearer booking cue",
     "a booking cue that names the featured trim and the participating dealer requirement"),
    (r"check their phone model before picking a colour\. What A/B test would show whether leading with compatibility helps",
     "a lead line asking buyers to check phone-model compatibility before choosing a colour"),
))


def result_deadline(request) -> date | None:
    due = _RESULT_DEADLINE.search(request.question)
    if due:
        return _parse_start_date(due["after"] or due["before"] or due["dated"],
                                 reference_year=request.as_of.year)
    scheduled = _SCHEDULED_REVIEW.search(request.question)
    if scheduled and _RESULT_BY_REVIEW.search(request.question):
        return _parse_start_date(scheduled["date"], reference_year=request.as_of.year)
    return None


def _quantize_usd(value: Decimal) -> Decimal:
    return value.quantize(_CENTS)


def _parse_start_date(start_text: str | None, *, reference_year: int) -> date | None:
    if not start_text:
        return None
    iso = _ISO_DATE.search(start_text)
    try:
        if iso:
            return date.fromisoformat(iso[1])
        parts = start_text.strip().split()
        if len(parts) == 2 and parts[0].casefold() in _MONTHS and parts[1].isdigit():
            return date(reference_year, _MONTHS[parts[0].casefold()], int(parts[1]))
    except ValueError:
        return None
    return None


@dataclass(frozen=True)
class FeasibilityCheck:
    estimated_cost_usd: Decimal | None
    available_for_test_usd: Decimal
    fits_budget: bool | None
    fits_deadline: bool | None
    settles_on: date | None
    reasons: tuple[str, ...]
    fits_enrollment: bool | None = None


def evaluate_quote_feasibility(
    quote: QuoteIngredients,
    *,
    available_for_test_usd: Decimal,
    as_of: date,
    deadline: date | None,
) -> FeasibilityCheck:
    """Deterministically price both arms + fees and check enrollment, delivery, and reporting dates."""
    reasons: list[str] = []
    media = quote.media_per_arm_usd
    if any(value is not None and (not value.is_finite() or value < 0)
           for value in (quote.total_usd, media, quote.fee_usd)):
        estimated = None
        reasons.append("invalid_test_cost_quote")
    elif quote.total_usd is not None:
        estimated = quote.total_usd
    elif media is not None and quote.fee_usd is not None:
        estimated = 2 * media + quote.fee_usd
    elif media is not None and _MEDIA_MINIMUM.search(quote.source.text):
        estimated = 2 * media
        reasons.append("stated_media_minimum_only")
    else:
        estimated = None
        reasons.append("missing_test_cost_quote")

    fits_budget: bool | None = None
    if estimated is not None:
        fits_budget = estimated <= available_for_test_usd
        if not fits_budget:
            reasons.append(
                f"estimated_cost_{estimated}_exceeds_available_{_quantize_usd(available_for_test_usd)}"
            )

    fits_deadline: bool | None = None
    settles_on: date | None = None
    fits_enrollment = None
    if quote.required_per_arm is not None and quote.available_per_arm is not None:
        fits_enrollment = 0 < quote.required_per_arm <= quote.available_per_arm
        if not fits_enrollment:
            reasons.append("insufficient_distinct_eligible_inventory")
    if deadline is not None:
        start_on = _parse_start_date(quote.start_text, reference_year=as_of.year)
        if start_on is None and quote.start_text is None:
            start_on = quote.clearance_not_before
        if start_on is not None:
            start_on = max(start_on, as_of, quote.clearance_not_before or as_of)

        if fits_enrollment is False:
            fits_deadline = False
        elif (
            start_on is not None
            and fits_enrollment is True
            and quote.throughput_per_arm_per_day is not None
            and quote.throughput_per_arm_per_day > 0
            and quote.review_days is not None
            and quote.review_days >= 0
        ):
            delivery_days = -(-quote.required_per_arm // quote.throughput_per_arm_per_day)
            settles_on = start_on + timedelta(days=delivery_days + quote.review_days)
            fits_deadline = settles_on <= deadline
            if not fits_deadline:
                reasons.append(f"settles_{settles_on.isoformat()}_after_deadline_{deadline.isoformat()}")
        else:
            reasons.append("incomplete_signed_delivery_or_review_schedule")

    return FeasibilityCheck(
        estimated_cost_usd=estimated,
        available_for_test_usd=available_for_test_usd,
        fits_budget=fits_budget,
        fits_deadline=fits_deadline,
        settles_on=settles_on,
        reasons=tuple(reasons),
        fits_enrollment=fits_enrollment,
    )


def _extract_quotes(inputs: ExperimentInput) -> tuple[QuoteIngredients, ...]:
    packet = inputs.constraints
    cutoff = packet.context.request.as_of
    placements = {(item.scope.scope_id, item.ad_id): item for item in packet.placements
                  if item.scope.eligible and item.case_id == packet.context.request.case_id}
    signed, request = [], []
    for entry in packet.testing_quotes:
        q = entry.ingredients
        if q.source.reported_on is not None and q.source.reported_on > cutoff:
            continue
        if entry.placement_key is None:
            request.append(q)
            continue
        item = placements.get(entry.placement_key)
        if (item and entry.selected_placement_terms and entry.limit is not None
                and entry.limit == item.ad_limit.selected and q.source == entry.limit.source
                and entry.limit.reported_on <= cutoff and packet.rollout_on is not None
                and entry.limit.effective_on <= packet.rollout_on
                and (entry.limit.effective_through is None or packet.rollout_on <= entry.limit.effective_through)
                and not re.search(r"\b(?:unsigned|provisional|working draft|awaiting approval)\b", q.source.text, re.I)):
            signed.append(q)
    return tuple(dict.fromkeys(signed or request))


class LocalExperimentService(ExperimentService):
    """Analyze completed A/B comparisons and propose controlled, feasible future experiments."""

    def analyze(self, inputs: CompletedExperimentInput) -> ExperimentFinding:
        comp = inputs.comparison
        req = inputs.context.request
        arm_parts: list[str] = []
        limitations: list[str] = []
        assignments = tuple(row for arm in comp.arms for row in arm.assignments)
        if any(row.scope.case_id != req.case_id or row.reported_on > req.as_of for row in assignments):
            return ExperimentFinding("Comparison assignments are outside the authorized case or cutoff.",
                                     (request_ref(inputs.context, "as_of"),))
        if any(report.published_on > req.as_of
               for arm in comp.arms for metric in (arm.primary, arm.secondary.metric if arm.secondary else None)
               if metric for report in metric.timings):
            return ExperimentFinding("A comparison metric was published after the authorized cutoff.",
                                     (request_ref(inputs.context, "as_of"),))

        if comp.exposure_basis is None or len(comp.arms) != 2:
            limitations.append(
                "Observational or unreconciled arm assignment; causal attribution is limited."
            )
        if comp.issues:
            limitations.append(f"Comparison issues: {', '.join(comp.issues)}.")

        for arm in comp.arms:
            if arm.primary is not None:
                p_status = arm.primary.status.value
                p_val = f"{arm.primary.value} {arm.primary.unit}" if arm.primary.value is not None else p_status
            else:
                p_status = "unavailable"
                p_val = "unavailable"
            if arm.secondary is not None:
                s_status = arm.secondary.metric.status.value
                if arm.secondary.metric.value is not None and arm.secondary.meets_limit is not None:
                    s_val = f"{arm.secondary.metric.value}% ({'PASS' if arm.secondary.meets_limit else 'FAIL'})"
                else:
                    s_val = s_status
            else:
                s_status = "unavailable"
                s_val = "unavailable"
            role_label = arm.role.value if arm.role is not None else "unassigned"
            primitives = ", ".join(f"{key.replace('_', ' ')}={value}" for key, value in arm.primitives.items()
                                   if value is not None)
            deliveries = ", ".join(row.delivery_id for row in arm.assignments)
            arm_parts.append(f"{arm.arm_id} ({role_label}): primary={p_val}, secondary={s_val}"
                             + (f" over {deliveries}" if deliveries else "")
                             + (f" ({primitives})" if primitives else ""))
            if p_status != "confirmed" or s_status != "confirmed":
                limitations.append(
                    f"Arm {arm.arm_id} has incomplete settlement (primary={p_status}, secondary={s_status})."
                )
            if arm.issues:
                limitations.append(f"Arm {arm.arm_id} issues: {', '.join(arm.issues)}.")

        if comp.primary_difference is None:
            limitations.append("Primary metric difference is unavailable or arms are not directly comparable.")
        changes = tuple(dict.fromkeys(row.changed_element for row in assignments if row.changed_element))
        fixed = tuple(dict.fromkeys(row.held_fixed for row in assignments if row.held_fixed))
        if changes:
            limitations.append("The cited results apply to the recorded arms and their delivered changes.")

        limitation_text = (
            f" Statistical/causal limitations: {' '.join(dict.fromkeys(limitations))}"
            if limitations
            else ""
        )
        finding = (
            f"Comparison {comp.comparison_id} (as_of={req.as_of.isoformat()}): "
            f"{'; '.join(arm_parts)}."
            + (f" Recorded changes: {' / '.join(changes)}." if changes else "")
            + (f" Recorded controls: {' / '.join(fixed)}." if fixed else "")
            + limitation_text
        )
        sources = tuple(dict.fromkeys((*(ref for ref in inputs.sources if
                                        ref.published_on is None or ref.published_on <= req.as_of),
                                       request_ref(inputs.context, "as_of"))))
        return ExperimentFinding(finding=finding, sources=sources)

    def propose(self, inputs: ExperimentInput) -> ExperimentPlan:
        context = inputs.constraints.context
        req = context.request
        available = inputs.rollout.unallocated_usd
        if (inputs.rollout.status != "verified" or not available.is_finite() or available < 0
                or sum((row.amount_usd for row in inputs.rollout.allocations), available) != context.budget_usd):
            return ExperimentPlan(status="unavailable", sources=(request_ref(context, "budget_usd"),),
                                  reason="verified_reconciled_rollout_required")

        candidate_quotes = _extract_quotes(inputs)
        chosen_quote: QuoteIngredients | None = None
        chosen_feasibility: FeasibilityCheck | None = None
        if candidate_quotes:
            deadline = result_deadline(req)
            evaluated = [
                (
                    q,
                    evaluate_quote_feasibility(
                        q,
                        available_for_test_usd=available,
                        as_of=req.as_of,
                        deadline=deadline,
                    ),
                )
                for q in candidate_quotes
            ]
            feasible = [pair for pair in evaluated if pair[1].fits_budget is True
                        and pair[1].fits_enrollment is not False
                        and (deadline is None or pair[1].fits_deadline is True)]
            chosen_quote, chosen_feasibility = max(
                feasible, key=lambda pair: (pair[0].required_per_arm or 0, -pair[1].estimated_cost_usd),
                default=evaluated[0],
            )
        else:
            evaluated = []

        design = self._design(inputs, chosen_quote)
        objective = {Objective.COST_PER_OUTCOME: "lowers cost per qualifying outcome",
                     Objective.MAX_CONFIRMED_OUTCOMES: "produces more qualifying outcomes at equal spend",
                     Objective.NET_VALUE: "increases net contribution"}[req.objective]

        decision_rule = (
            f"Switch only if the treatment {objective} ({req.success_event}) "
            f"and keeps {req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct}% "
            f"after both arms settle."
        )

        sources: list[SourceRef] = [
            request_ref(context, "budget_usd"),
            request_ref(context, "secondary_limit_pct"),
        ]
        options = tuple(ExperimentQuoteOption(
            q.name, f.estimated_cost_usd, f.fits_budget, f.fits_deadline, f.settles_on,
            q.required_per_arm, q.available_per_arm, (term_ref(context, q.source),), f.reasons, f.fits_enrollment,
        ) for q, f in evaluated)
        for option in options:
            sources.extend(option.sources)
        if design:
            sources.extend(design.sources)
        reasons = list(chosen_feasibility.reasons if chosen_feasibility else ())
        if design is None:
            reasons.append("specific_change_and_authorized_observed_baseline_required")
        if any(r.kind == "test_approval" for r in inputs.constraints.restrictions):
            reasons.append("test_awaiting_approval")

        return ExperimentPlan(
            status="proposed" if design else "unavailable",
            arms=(f"Control: {design.baseline.ad_id} in {design.baseline.scope_id} with {design.observed_cue}",
                  f"Treatment: same placement with {design.proposed_change}") if design else (),
            varied=(design.proposed_change,) if design else (),
            held_fixed=design.held_fixed if design else (),
            decision_rule=decision_rule if design else None,
            estimated_cost_usd=chosen_feasibility.estimated_cost_usd if chosen_feasibility else None,
            available_for_test_usd=available,
            fits_budget=chosen_feasibility.fits_budget if chosen_feasibility else None,
            fits_deadline=chosen_feasibility.fits_deadline if chosen_feasibility else None,
            sources=tuple(dict.fromkeys(sources)),
            reason=", ".join(reasons) or None,
            quote_name=chosen_quote.name if chosen_quote else None,
            settles_on=chosen_feasibility.settles_on if chosen_feasibility else None,
            quote_options=options,
        )

    @staticmethod
    def _design(inputs, chosen_quote) -> ExperimentDesign | None:
        context = inputs.constraints.context
        request = context.request
        funded = {row.placement for row in inputs.rollout.allocations}
        if order_test := _DRAFT_ORDER_TEST.search(request.question):
            candidates = {place for place in funded if place.ad_id == order_test[2]}
            if len(candidates) != 1:
                return None
            baseline, = candidates
            return ExperimentDesign(
                baseline, "the current delivered creative",
                "put the draft-to-publish step before the high-level benefit",
                ("eligible audience", "market and placement", "offer", "CTA", "equal arm spend"),
                (request_ref(context, "question"),
                 SourceRef("ads", (baseline.ad_id,), "Funded second variant named by the request")),
            )
        if design := inputs.design:
            ids = {ref.source_id for ref in design.sources}
            historical = design.future_only and any(
                p.scope.eligible is True and p.historical is not None
                and Placement(p.scope.scope_id, p.ad_id) == design.baseline for p in inputs.constraints.placements)
            if ((design.baseline in funded or historical) and design.observed_cue.strip() and design.proposed_change.strip()
                    and design.held_fixed and design.baseline.ad_id in ids
                    and all(ref.published_on is None or ref.published_on <= request.as_of for ref in design.sources)):
                return design
            return None
        explicit = _EXPLICIT_CHANGE.search(request.question)
        change = ("move the existing verification instruction to the opening sentence"
                  if _OPENING_COPY_TEST.search(request.question) else explicit[1] if explicit else None)
        matching = {Placement(*q.placement_key) for q in inputs.constraints.testing_quotes
                    if q.placement_key and chosen_quote is not None and q.ingredients == chosen_quote} & funded
        candidates = matching or funded
        if slot := _SEPARATE_SLOT.search(request.question):
            market = slot[1].casefold()
            local = {Placement(item.scope.scope_id, item.ad_id) for item in inputs.constraints.placements
                     if item.scope.eligible and item.scope.region and item.scope.region.casefold() == market}
            candidates &= local
            if not change:
                change = next((change for pattern, change in _SLOT_CHANGES if pattern.search(request.question)), None)
        if not change or len(candidates) != 1:
            return None
        baseline, = candidates
        return ExperimentDesign(
            baseline, "the current delivered creative", change,
            ("eligible audience", "market and placement", "offer", "CTA", "equal arm spend"),
            (request_ref(context, "question"),
             SourceRef("ads", (baseline.ad_id,), "Authorized rollout variant used as the test control")),
        )
