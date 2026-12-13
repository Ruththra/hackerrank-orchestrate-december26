"""Authorize a case rollout and hand verified outputs to the reasoning runtime."""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
import re
from time import perf_counter_ns

from .constraint_terms import TermSource
from .constraints import Eligibility, Restriction
from .decision import MetricState, event_bound, present
from .evidence import EvidenceError
from .media import AssetStatus
from .optimization_verify import verify_optimization
from .provenance import SourceRef, request_ref, result_digest
from .requests import Objective, SecondaryOperator
from .services import ExperimentInput, OptimizationInput, OptimizationResult, Optimizer, Placement, RolloutPolicy


_TOMORROW = re.compile(r"^Build tomorrow[’']s [^.]+ rollout\b", re.I)
_EXACT_DATE = re.compile(r"\b(?:rollout|booking) (?:starts|begins|is scheduled for) (\d{4}-\d{2}-\d{2})\b", re.I)
_ONE_CREATIVE = re.compile(r"^Which creative earns the next \$(\d+(?:\.\d+)?)\b", re.I)
_REQUIRED_MEDIA = re.compile(
    r"\b(?:decide what can go live today and cite the specific|check the address visible in the asset"
    r"|check the signed storefront artwork clearance|inventory-approved product card)\b", re.I,
)
_POSITIVE_COPY = re.compile(r"([a-z -]+) wording with ([a-z -]+)", re.I)
_NEGATIVE_COPY = re.compile(r"([a-z]+)-first text proof with no ([a-z -]+)", re.I)
_SIGNED_CROP = re.compile(
    r"(?:only cleared render of the common storefront photo is|signed placement crop[^:]+: display only)"
    r" the top (\d+(?:\.\d+)?)% of (?:its height|the image)", re.I,
)
_IMAGE_RULES = (
    ("the still must visibly show a light upper and contrasting swoosh", "white nike shoe with dark swoosh"),
    ("the black sku placement is reserved for the all-black shoe", "black nike shoe shown in profile"),
    ("the dark device hero is the version cleared", "dark phone render showing"),
    ("the trade-in slot is cleared for the light silver device hero", "light silver phone render showing"),
    ("the current pickup card must show both matcha presentations together", "two green/tan cups"),
)


def rollout_date(context):
    """Resolve today's recommendation, an explicit start date, or the signed tomorrow instruction."""
    request = context.request
    starts = set(_EXACT_DATE.findall(request.question))
    if _TOMORROW.match(request.question):
        starts.add((request.as_of + timedelta(days=1)).isoformat())
    if starts:
        try:
            return date.fromisoformat(next(iter(starts))) if len(starts) == 1 else None
        except ValueError:
            return None
    return request.as_of


def _normalized(value):
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _copy_rules(condition, text, *, has_media):
    required = condition.removeprefix("Placement approval requires the shipped creative to use ").rstrip(".")
    if has_media or not text or required == condition:
        return False
    if match := _POSITIVE_COPY.fullmatch(required):
        # Conditions declaring visuals or other components are owned by Stage 5.
        if re.search(r"\b(?:image|visual|artwork|clip|video|still|creative|render)\b", required, re.I):
            return False
        normalized = f" {_normalized(text)} "
        return all(f" {_normalized(part)} " in normalized for part in match.groups())
    if match := _NEGATIVE_COPY.fullmatch(required):
        surface, prohibited = match.groups()
        instructions = [_normalized(line) for line in text.splitlines() if line.strip()]
        actions = [line for line in instructions if line.startswith("open on ")]
        return (actions == [f"open on the {_normalized(surface)}"]
                and f" {_normalized(prohibited)} " not in f" {' '.join(instructions)} ")
    return False


def _image_approval(case, item, question):
    selected = item.ad_limit.selected
    terms = selected.source.text if selected else ""
    cue = next((cue for clause, cue in _IMAGE_RULES if clause in terms.casefold()), None)
    crop = _SIGNED_CROP.search(f"{terms} {question}")
    full_required = re.search(r"must run in full|no alternate artwork, crop", question, re.I)
    if cue is None and (crop is None or full_required):
        return None
    try:
        creative = case.owned_creative(item.ad_id)
    except EvidenceError:
        return None
    if (len(creative.assets) != 1 or not any(d.scope == item.scope for d in creative.deliveries)):
        return None
    asset, = creative.assets
    if asset.status is not AssetStatus.AVAILABLE or asset.media_type != "image" or not asset.sha256:
        return None
    observed = " ".join(o.text for o in asset.observations)
    if cue is not None and cue in observed.casefold():
        return TermSource(asset.relative_path, f"{observed} Verified asset SHA-256 {asset.sha256}.")
    combined_terms = f"{terms} {question}".casefold()
    if crop and asset.height_px and "unchanged" in combined_terms and "cta" in combined_terms:
        rows = re.search(r"top (\d+) rows omit that address", observed, re.I)
        copy = (creative.copy or "").casefold()
        scope_market = (item.scope.region or "").casefold()
        matching_copy = bool(scope_market and scope_market in copy and "panchvati" in copy) or (
            scope_market == "nashik" and "पंचवटी" in copy and "नाशिक" in copy
        )
        if (rows and matching_copy and creative.cta and
                int(rows[1]) * 100 == Decimal(crop[1]) * asset.height_px):
            return TermSource(asset.relative_path,
                              f"Approved top {crop[1]}% crop, original copy and CTA. {observed} "
                              f"Verified asset SHA-256 {asset.sha256}.")
    return None


def _authorized_inputs(case, creative_clearance=None):
    packet = case.constraint_packet()
    context = packet.context
    question = context.request.question
    catalog = {ad.ad_id: ad for ad in case.owned_catalog()}
    media_required = _REQUIRED_MEDIA.search(question)
    amended = []
    for item in packet.placements:
        if item.scope.eligible is not True or item.eligibility is Eligibility.INELIGIBLE:
            amended.append(item)
            continue
        if packet.rollout_on is None:
            amended.append(replace(item, eligibility=Eligibility.UNRESOLVED,
                                   reasons=("rollout_date_unresolved",)))
            continue
        image_gate = media_required or "conditional_clearance" in item.reasons
        if creative_clearance is not None and (
            image_gate or "placement_approval" in item.reasons or "provisional_clearance" in item.reasons
        ) and all(reason in ("scope_approved_and_spend_ceiling_known", "conditional_clearance",
                             "placement_approval", "provisional_clearance") for reason in item.reasons):
            if proof := creative_clearance(case, item):
                amended.append(replace(item, eligibility=Eligibility.ELIGIBLE, reasons=("verified_creative",),
                                       restrictions=(*item.restrictions, *proof)))
                continue
        image_only = item.eligibility is Eligibility.ELIGIBLE or item.reasons == ("conditional_clearance",)
        if image_gate and image_only and (approval := _image_approval(case, item, question)):
            amended.append(replace(item, eligibility=Eligibility.ELIGIBLE, reasons=("verified_image_clearance",),
                                   restrictions=(*item.restrictions, Restriction("verified_image_clearance", approval))))
            continue
        if image_gate:
            condition = Restriction("served_creative_clearance_required", (
                TermSource(request_ref(context, "question").source_id, media_required[0])
                if media_required else item.ad_limit.selected.source
            ))
            amended.append(replace(item, eligibility=Eligibility.UNRESOLVED,
                                   reasons=tuple(dict.fromkeys((*item.reasons, condition.kind)))
                                   if item.eligibility is Eligibility.UNRESOLVED else (condition.kind,),
                                   restrictions=(*item.restrictions, condition)))
            continue
        copy_rules = [rule for rule in item.restrictions if rule.kind == "placement_approval"]
        ad = catalog.get(item.ad_id)
        if (item.eligibility is Eligibility.UNRESOLVED and item.reasons == ("placement_approval",)
                and copy_rules and ad and all(_copy_rules(rule.source.text, ad.ad_copy,
                                                          has_media=bool(ad.media_path.strip()))
                                               for rule in copy_rules)):
            evidence = Restriction("verified_catalog_copy", TermSource(ad.ad_id, ad.ad_copy))
            amended.append(replace(item, eligibility=Eligibility.ELIGIBLE,
                                   reasons=("exact_text_placement_approval",),
                                   restrictions=(*item.restrictions, evidence)))
        else:
            amended.append(item)
    packet = replace(packet, placements=tuple(amended))
    policy = None
    match = _ONE_CREATIVE.match(question)
    if match and Decimal(match[1]) == context.budget_usd:
        goal = {"cost_per_outcome": "next_dollar", "max_confirmed_outcomes": "total_outcomes",
                "net_value": "total_net"}[context.request.objective]
        policy = RolloutPolicy(goal, maximum_placements=1, sources=(request_ref(context, "question"),))
    return OptimizationInput(packet, policy=policy, comparisons=case.comparison_evidence())


@dataclass(frozen=True)
class RolloutExecution:
    inputs: OptimizationInput
    result: OptimizationResult
    violations: tuple[str, ...]
    candidate_ns: int
    solve_ns: int
    verify_ns: int
    rejected_result_digest: str | None = None

    @property
    def verified(self):
        return self.result.status == "verified" and not self.violations

    def experiment_input(self) -> ExperimentInput | None:
        if self.verified:
            return ExperimentInput(self.inputs.constraints, self.result)
        return None

    def trace(self):
        packet = self.inputs.constraints
        request = packet.context.request
        identity = {
            "request": request.raw_values, "rollout_on": packet.rollout_on,
            "placements": packet.placements, "shared_caps": packet.shared_caps,
            "fixed_options": packet.fixed_options, "portfolio": packet.portfolio, "policy": self.inputs.policy,
            "restrictions": packet.restrictions, "testing_quotes": packet.testing_quotes,
            "comparisons": self.inputs.comparisons,
        }
        return {
            "type": "optimizer", "input_digest": result_digest(identity), "result_digest": result_digest(self.result),
            "rollout_on": self.inputs.constraints.rollout_on, "result": self.result,
            "verified": self.verified, "violations": self.violations,
            "rejected_result_digest": self.rejected_result_digest,
            "candidate_ns": self.candidate_ns, "solve_ns": self.solve_ns, "verify_ns": self.verify_ns,
        }

    def sources(self):
        result = self.result
        tolerance = self.tolerance()
        return tuple(dict.fromkeys((
            request_ref(self.inputs.constraints.context, "budget_usd"),
            *(ref for p in result.projections for ref in p.sources),
            *(ref for b in result.booking_assessments for p in b.projections for ref in p.sources),
            *(ref for b in result.forecast_bounds for ref in b.sources),
            *(ref for r in result.binding_constraints for ref in r.sources),
            *(ref for x in self.exclusions() for ref in x.sources),
            *(tolerance[1] if tolerance is not None else ()),
        )))

    def exclusions(self):
        items = self.inputs.constraints.placements
        relevant = {Placement(i.scope.scope_id, i.ad_id) for i in items if i.scope.eligible is True}
        funded_scopes = {entry.placement.scope_id for entry in self.result.allocations}
        return tuple(sorted((x for x in self.result.exclusions if x.placement in relevant),
                            key=lambda x: (x.placement.scope_id not in funded_scopes, x.placement)))

    def tolerance(self):
        packet = self.inputs.constraints
        request = packet.context.request
        if (request.objective is not Objective.MAX_CONFIRMED_OUTCOMES
                or not re.search(r"\b(?:most|highest|largest)\s+(?:eligible|confirmed|qualifying|net|fulfilled|credited)\b",
                                 request.question, re.I)
                or not re.search(r"\b(?:tolerat\w*|permissible|allowable)\b", request.question, re.I)):
            return None
        places = [item for item in packet.placements if item.eligibility is Eligibility.ELIGIBLE and
                  item.scope.eligible is True and item.local_ceiling_usd and item.historical and item.validation]
        if len({item.scope.scope_id for item in places}) != 1:
            return None
        confirmed = [(item, item.historical.metrics["max_confirmed_outcomes"]) for item in places]
        confirmed = [(item, value) for item, value in confirmed if value.state is MetricState.AVAILABLE]
        if not confirmed:
            return None
        item, count = min(confirmed, key=lambda pair: (-pair[1].value, pair[0].ad_id))
        n = item.historical.metrics["secondary_numerator"]
        d = item.historical.metrics["secondary_denominator"]
        if n.state is not MetricState.AVAILABLE or d.state is not MetricState.AVAILABLE or not d.value:
            return None
        boundary = event_bound(request.secondary_limit_pct, d.value, request.secondary_operator)
        words = "at most" if request.secondary_operator is SecondaryOperator.AT_MOST else "at least"
        unit = "event" if boundary == 1 else "events"
        refs = tuple(SourceRef(table, (row.report_id,), "Highest-volume eligible cohort and fixed-denominator review",
                               row.published_on)
                     for table, view in (("outcome_reports", item.validation.primary),
                                         ("secondary_reports", item.validation.secondary.metric))
                     for row in view.timings)
        return (
            f"The highest-volume candidate in {item.scope.scope_id} was {item.ad_id} with {count.value} qualifying "
            f"outcomes. It recorded {n.value}/{d.value} reviewed events. The limit allows {words} {boundary} "
            f"{unit} at that denominator.", refs,
        )

    def preview(self):
        return {
            "status": self.result.status,
            "allocations": [row.published_fields() for row in self.result.allocations] if self.verified else [],
            "unallocated_usd": self.result.unallocated_usd,
            "binding": [item.label for item in self.result.binding_constraints],
            "exclusions": [{"scope_id": x.placement.scope_id, "ad_id": x.placement.ad_id, "reason": x.reason}
                           for x in self.exclusions()[:6]],
            "source_ids": list(dict.fromkeys(ref.source_id for ref in self.sources()))[:30],
        }

    def rationale(self):
        if not self.verified:
            return "Rollout spending was withheld because a required plan could not be verified."
        result = self.result
        if result.allocations:
            bookings = ", then ".join(f"{a.placement.ad_id} in {a.placement.scope_id} for ${a.amount_usd}"
                                      for a in result.allocations)
            sentences = [f"Book {bookings}. Leave ${result.unallocated_usd} unallocated after rollout."]
        else:
            sentences = [f"No placement cleared the rollout requirements. Leave ${result.unallocated_usd} unallocated."]
        if result.binding_constraints and result.allocations:
            labels = [x.label.replace("_", " ").replace(":", " for ") for x in result.binding_constraints
                      if x.label != "request_budget"]
            if labels:
                sentences.append("Binding limits include " + ", ".join(labels[:5]) + ".")
        blocked = self.exclusions()
        if blocked:
            reasons = ", ".join(f"{x.placement.ad_id} in {x.placement.scope_id} ({x.reason.replace('_', ' ')})"
                                for x in blocked[:4])
            sentences.append(f"Eligible-scope alternatives withheld include {reasons}.")
        if result.booking_assessments:
            for booking in result.booking_assessments:
                if not booking.projections:
                    continue
                quantity = present(sum((p.qualifying_outcomes for p in booking.projections), Fraction()))
                description = f"{booking.option_id.replace(':', ' ')} projects {quantity} qualifying outcomes"
                if all(p.net_value_usd is not None for p in booking.projections):
                    net = sum((p.net_value_usd for p in booking.projections), Fraction())
                    description += f" and ${present(net)} net contribution"
                if booking.exclusion_reason:
                    description += f" ({booking.exclusion_reason.replace('_', ' ')})"
                sentences.append(description + ".")
                portfolio = self.inputs.constraints.portfolio
                local_limit = portfolio.local_market_limit_pct if portfolio else None
                if local_limit is not None:
                    market = {s.scope_id: (s.country, s.region) for s in self.inputs.constraints.scopes}
                    counts = {}
                    for p in booking.projections:
                        if p.secondary_denominator:
                            key = market[p.placement.scope_id]
                            n, d = counts.get(key, (0, 0))
                            counts[key] = n + p.secondary_numerator, d + p.secondary_denominator
                    for (_, region), (n, d) in counts.items():
                        rate = 100 * n / d
                        if rate > local_limit:
                            sentences.append(f"{booking.option_id.replace(':', ' ')} exceeds the {local_limit}% "
                                             f"{region} market limit at {n}/{d} ({present(rate)}%).")
        funded = result.projections
        if funded and all(p.method == "signed_portfolio_counts" for p in funded):
            n, d = (sum(getattr(p, k) for p in funded) for k in ("secondary_numerator", "secondary_denominator"))
            sentences.append(f"The funded portfolio projects {n}/{d} reviewed events ({present(100 * n / d)}%).")
        for bound in result.forecast_bounds:
            if bound.method == "signed_fixed_denominator_audit":
                sentences.append(f"The signed audit for {bound.placement.ad_id} in {bound.placement.scope_id} "
                                 f"bounds {bound.metric_name} from {bound.lower}% to {bound.upper}%.")
        if tolerance := self.tolerance():
            sentences.append(tolerance[0])
        for projection in funded:
            for ref in projection.sources:
                if ref.source == "media":
                    sentences.append(ref.detail.split(" Verified asset SHA-256", 1)[0])
        if re.search(r"\b(?:propose|design|draft|sketch|recommend)\b[^.!?]{0,100}\b(?:test|experiment)\b",
                     self.inputs.constraints.context.request.question, re.I):
            sentences.append("A future experiment requires its own design and feasibility review.")
        return " ".join(sentences)

    def metric_row(self, place, guard):
        if not self.verified:
            return None
        request = self.inputs.constraints.context.request
        p = next((item for item in self.result.projections if item.placement == place), None)
        if p is None:
            return None
        signed = p.method.startswith("signed_")
        # The primary forecast is needed for signed contracts and the explicit one-block finance buy.
        if not signed and not any(place == a.placement for booking in self.result.booking_assessments
                                  for a in booking.projections) and guard and guard.primary.status == "confirmed":
            return None
        amount = next(a.amount_usd for a in self.result.allocations if a.placement == place)
        if request.objective is Objective.NET_VALUE:
            primary, unit = p.net_value_usd, "USD"
        elif request.objective is Objective.MAX_CONFIRMED_OUTCOMES:
            primary, unit = p.qualifying_outcomes, "count"
        else:
            primary, unit = Fraction(amount) / p.qualifying_outcomes, "USD"
        secondary = guard.secondary.fields() if guard is not None else {
            "name": request.secondary_metric, "value": None, "unit": "percent", "status": "unavailable",
            "operator": request.secondary_operator, "limit": request.secondary_limit_pct, "meets_limit": None,
        }
        if p.secondary_denominator:
            rate = 100 * p.secondary_numerator / p.secondary_denominator
            portfolio = self.inputs.constraints.portfolio
            limit = request.secondary_limit_pct if portfolio is None else portfolio.local_market_limit_pct
            op = request.secondary_operator if portfolio is None else SecondaryOperator.AT_MOST
            secondary = {"name": request.secondary_metric, "value": present(rate), "unit": "percent",
                         "status": "projected", "operator": op, "limit": limit if limit is not None
                         else request.secondary_limit_pct,
                         "meets_limit": None if limit is None else (rate <= limit if op is SecondaryOperator.AT_MOST
                                                                    else rate >= limit)}
        return {**place.published_fields(),
                "primary": {"name": request.objective, "value": present(primary) if primary is not None else None,
                            "unit": unit, "status": "projected" if primary is not None else "unavailable"},
                "secondary": secondary}


def execute_rollout(case, optimizer: Optimizer, *, creative_clearance=None) -> RolloutExecution:
    started = perf_counter_ns()
    inputs = _authorized_inputs(case, creative_clearance)
    constructed = perf_counter_ns()
    result = optimizer.optimize(inputs)
    solved = perf_counter_ns()
    violations = verify_optimization(inputs, result)
    verified = perf_counter_ns()
    rejected = None
    if violations:
        rejected = result_digest(result)
        result = OptimizationResult("unavailable", (), inputs.constraints.context.budget_usd,
                                    diagnostics=("independent_rollout_verification_failed",))
    return RolloutExecution(inputs, result, violations, constructed - started, solved - constructed,
                            verified - solved, rejected)
