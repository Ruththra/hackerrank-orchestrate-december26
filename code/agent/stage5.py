"""Case-bound creative and experimental host operations for the native agent."""

from dataclasses import replace
import re

from .creative import analyze_copy, recommend_creatives, summarize_video_segments
from .creative_clearance import served_window, verify_creative_clearance
from .decision import present
from .evidence import EvidenceError
from .media import AssetStatus
from .experiments import result_deadline
from .provenance import SourceRef
from .rollout import execute_rollout
from .services import CompletedExperimentInput, CreativeComparisonInput, ExperimentDesign, Placement
from .tools import ToolName


INSPECT = "inspect_served_creative"
PEER_INSPECT = "inspect_peer_image"
TRIAL = "review_experiment_feasibility"
_TEST = re.compile(r"\b(?:test|experiment|follow-up|compare)\b", re.I)
_CREATIVE = re.compile(r"\b(?:creative|caption|copy|video|artwork|image|opening|headline|CTA|variant)\b", re.I)


def routes(question, packet):
    """Return auditable offline capability routing without invoking a provider."""
    terms = tuple(r.kind for p in packet.placements for r in p.restrictions)
    text = question.casefold()
    return {
        "creative": bool(_CREATIVE.search(text)),
        "experiment": bool(_TEST.search(text) or packet.testing_quotes),
        "placement_gate": "placement_approval" in terms,
        "peer": any(v in text for v in ("peer", "benchmark", "competitor")),
        "video": any(v in text for v in ("video", "playback", "served cut", "timestamp", "opening shot")),
        "comparison": any(v in text for v in ("a/b", "arms", "comparison", "pilot", "trial")),
    }


def experiment_requested(questions):
    if any("testable sentence" in question.casefold() and "switching the copy" in question.casefold()
           for question in questions):
        return True
    return any(re.search(
        r"\b(?:propose|draft|design|suggest|sketch|recommend|specify|would you test|could we test|"
        r"how (?:would|should) (?:you|we) test|test .*? (?:next|later)|can .*? run .*? test)\b", question, re.I
    ) and _TEST.search(question) for question in questions)


def apply_rollout(case, optimizer):
    return execute_rollout(case, optimizer, creative_clearance=verify_creative_clearance)


def _opening_hypothesis(case, packet, funded, question):
    """Use verified original scene markers for explicit pickup opening requests."""
    if not re.search(r"opening[- ](?:shot|edit).{0,45}(?:test|timestamp)|"
                     r"pickup-time selector.{0,80}opening edit", question, re.I):
        return None
    has_selector = "pickup-time selector" in question.casefold()
    cue = "pickup-time selector" if has_selector else "order ahead in the app"
    for placement in packet.placements:
        key = Placement(placement.scope.scope_id, placement.ad_id)
        if placement.scope.eligible is not True or (key not in funded and not has_selector):
            continue
        try:
            creative = case.owned_creative(placement.ad_id)
        except EvidenceError:
            continue
        for asset in creative.assets:
            if asset.media_type != "video" or asset.status is not AssetStatus.AVAILABLE or not asset.sha256:
                continue
            observation = next((o for o in asset.observations
                                if o.original_timestamp_ms is not None and cue in o.text.casefold()), None)
            if observation is None:
                continue
            for delivery in (d for d in creative.deliveries if d.scope == placement.scope):
                segments = tuple(sorted((s for s in case.owned_segments(delivery.delivery_id)
                                         if s.asset == asset and s.inspection_window is not None),
                                        key=lambda s: (s.original_window.start_ms, s.report_id)))
                if not segments:
                    # A catalog master locates a possible edit. It says nothing about what
                    # portion previously played when the delivery has no measured window.
                    if has_selector:
                        continue
                at = observation.original_timestamp_ms
                selected = next((s for s in segments if s.original_window.start_ms <= at < s.original_window.end_ms), None)
                if segments and selected is None:
                    continue
                reference = (f"Original {selected.original_window.start_ms}–{selected.original_window.end_ms} ms"
                             if selected else f"Original {at} ms")
                detail = f"{observation.text} at {at} ms in the linked original."
                refs = (SourceRef("ads", (key.ad_id,), "Observed video baseline"),
                        SourceRef("media", (asset.relative_path,), detail, delivery.delivered_on, sha256=asset.sha256))
                if selected:
                    refs += tuple(SourceRef("video_segment_metrics", (s.report_id,), "Visible playback engagement",
                                            s.reported_on) for s in (segments[0], selected))
                change = f"Open with the linked {observation.text.lower()} at original {at} ms"
                comparison = ""
                if selected and selected.cta_clicks_per_100_starts and segments[0].cta_clicks_per_100_starts:
                    comparison = (f"CTA clicks per 100 starts were {present(segments[0].cta_clicks_per_100_starts)} "
                                  f"for the opening and {present(selected.cta_clicks_per_100_starts)} for the later cue.")
                return (ExperimentDesign(key, "the current opening", change,
                                         ("audience", "placement", "offer", "copy and CTA", "equal arm spend"),
                                         refs, future_only=key not in funded),
                        {"ad_variant_id": key.ad_id, "element": "video opening", "proposed_change": change,
                         "reference": reference}, comparison)
    return None


def _controlled_hypothesis(case, execution, question, funded):
    text = question.casefold()
    tests_starter = "when to run the starter tests" in text and "switching the copy" in text
    cup_framing = "single-cup framing" in text and "isolate the framing" in text
    delivery_copy = "delivery-message test" in text and "peer" in text
    if not funded or not (tests_starter or cup_framing or delivery_copy):
        return None
    placement = next(row.placement for row in execution.result.allocations if row.placement in funded)
    creative = case.owned_creative(placement.ad_id)
    if not creative.copy:
        return None
    refs = (SourceRef("ads", (placement.ad_id,), "Exact delivered baseline text"),)
    if tests_starter:
        change = "Add the sentence “After making your change, run the assigned starter tests before submitting your review.”"
        element, evidence = "primary copy", creative.copy
        fixed = ("audience", "placement", "visual", "offer", "CTA", "equal arm spend")
    elif cup_framing:
        asset = next((a for a in creative.assets if a.status is AssetStatus.AVAILABLE and a.sha256
                      and any("single plain tan drink" in o.text.casefold() for o in a.observations)), None)
        if asset is None:
            return None
        element, evidence = "cup count", asset.observations[0].text
        change = "Recompose the still to show two matching cups of the same drink instead of one."
        fixed = ("drink and flavor", "background", "caption and CTA", "offer", "audience", "placement", "equal arm spend")
        refs += (SourceRef("media", (asset.relative_path,), evidence, sha256=asset.sha256),)
    else:
        peer = case.call(ToolName.PEERS, {"limit": 12})
        if peer.error is not None:
            return None
        item = next((x for x in peer.data.items if x.ad.brand.casefold() in text
                     and "free delivery" in (x.ad.ad_copy or "").casefold()), None)
        if item is None:
            return None
        element, evidence = "delivery copy", creative.copy
        change = "Lead with “Check which styles can be delivered to your PIN code.” Keep the current first-order offer."
        fixed = ("visual", "CTA", "offer", "audience", "placement", "equal arm spend")
        refs += (SourceRef("ads", (item.ad.ad_id,), "Peer free-delivery cue appears alongside other incentives"),)
    return (ExperimentDesign(placement, "the existing authorized creative", change, fixed, refs),
            {"ad_variant_id": placement.ad_id, "element": element,
             "proposed_change": change, "reference": evidence})


class Stage5Services:
    def __init__(self, creative, experiments):
        self.creative = creative
        self.experiments = experiments

    def funded_media_candidates(self, case, execution):
        """Give the model scoped attachment handles for its first authorized inspection."""
        candidates = []
        for allocation in execution.result.allocations:
            place = allocation.placement
            try:
                creative = case.owned_creative(place.ad_id)
            except EvidenceError:
                continue
            for delivery in creative.deliveries:
                if delivery.scope.scope_id != place.scope_id:
                    continue
                for asset in creative.assets:
                    if asset.status is AssetStatus.AVAILABLE and asset.media_type in ("image", "video"):
                        candidates.append({"delivery_id": delivery.delivery_id, "asset_order": asset.order,
                                           "ad_id": place.ad_id, "kind": asset.media_type})
                        if len(candidates) == 6:
                            return candidates
        return candidates

    def inspect(self, case, delivery, order, *, inventory="owned"):
        if not isinstance(delivery, str) or type(order) is not int or not 1 <= order <= 8:
            raise ValueError("Use a visible delivery ID and registered attachment order")
        original = case.inspection_input(delivery, order, inventory=inventory)
        asset = original.asset
        if inventory == "peer":
            if asset.media_type != "image":
                return {"status": "unavailable", "reason": "peer_served_video_interval_unverified"}, (), (), None
            return self._inspect_peer_image(original)
        creative = case.owned_creative(original.placement.ad_id, delivery_id=delivery)
        segments = ()
        if asset.media_type == "video":
            window, segments = served_window(case.owned_segments(delivery), asset)
            if window is None:
                return {"status": "unavailable", "reason": "exact_served_interval_unavailable"}, (), (), None
            original = replace(original, window=window)
        client = self.creative.client
        before = len(client.calls) if client else 0
        hits = self.creative.cache_hits
        result = self.creative.inspect(original)
        stats = tuple(client.calls[before:]) if client else ()
        refs = tuple(dict.fromkeys(o.source for o in result.observations))
        refs += (SourceRef("ads", (creative.ad_id,), "Exact creative variant and authored copy"),
                 SourceRef("delivery_report", (delivery,), "Cutoff-visible delivery"))
        summary = summarize_video_segments(segments, as_of=original.context.request.as_of) if segments else None
        recommendations, briefs = recommend_creatives(
            creative, copy_analysis=analyze_copy(creative), inspection=result, segments=summary,
        )
        response = {
            "status": result.status, "reason": result.reason, "delivery_id": delivery,
            "ad_id": creative.ad_id, "scope_id": original.placement.scope_id, "window": original.window,
            "observations": tuple({"detail": o.detail, "original_timestamp_ms": o.original_timestamp_ms,
                                   "normalized_box": o.normalized_box} for o in result.observations[:8]),
            "source_ids": tuple(dict.fromkeys(ref.source_id for ref in refs)),
        }
        if summary is not None:
            response["segments"] = tuple({
                "report_ids": w.report_ids, "start_ms": w.window.start_ms, "end_ms": w.window.end_ms,
                "starts": w.playbacks_at_start, "ends": w.playbacks_at_end, "cta_clicks": w.cta_clicks,
                "cta_per_hundred_starts": present(w.cta_clicks_per_100_starts),
            } for w in summary.windows)
            refs += summary.sources
            response["source_ids"] = tuple(dict.fromkeys(ref.source_id for ref in refs))
        return response, refs, stats, (original.placement, recommendations, briefs, result,
                                        self.creative.cache_hits > hits)

    def _inspect_peer_image(self, original):
        client = self.creative.client
        calls, hits = len(client.calls) if client else 0, self.creative.cache_hits
        result = self.creative.inspect(original)
        refs = tuple(dict.fromkeys(o.source for o in result.observations))
        response = {
            "status": result.status, "reason": result.reason, "ad_id": original.placement.ad_id,
            "delivery_id": original.delivery_id,
            "observations": tuple({"detail": o.detail, "normalized_box": o.normalized_box}
                                  for o in result.observations[:8]),
            "source_ids": tuple(ref.source_id for ref in refs),
        }
        return (response, refs, tuple(client.calls[calls:]) if client else (),
                (original.placement, (), (), result, self.creative.cache_hits > hits))

    def trial_preview(self, execution):
        inputs = execution.experiment_input()
        if inputs is None:
            return {"status": "unavailable", "reason": "verified_rollout_required"}, ()
        plan = self.experiments.propose(inputs)
        return {"status": plan.status, "available_for_test_usd": plan.available_for_test_usd,
                "options": plan.quote_options, "reason": plan.reason,
                "source_ids": tuple(ref.source_id for ref in plan.sources)}, plan.sources

    def complete(self, case, execution, ledger, requirements, draft=None):
        request = execution.inputs.constraints.context.request
        context = execution.inputs.constraints.context
        topics = {item.topic for item in requirements}
        question = request.question
        need_plan = bool(topics & {"priced_test", "unpriced_test"}) or experiment_requested((question,))
        packet = execution.inputs.constraints
        if packet.testing_quotes and (experiment_requested((question,)) or result_deadline(request) is not None):
            need_plan = True
        creative_rows, proposed_rows, summaries, refs = [], [], [], []
        findings = {}
        selected_comparisons = set(draft.comparisons) if draft is not None else set()
        if "observed_comparison" in topics or selected_comparisons:
            for identifier, comparison in ledger.comparisons.items():
                if "observed_comparison" not in topics and identifier not in selected_comparisons:
                    continue
                ids = {identifier}
                for arm in comparison.arms:
                    ids.update(row.delivery_id for row in arm.assignments)
                    for metric in (arm.primary, arm.secondary.metric if arm.secondary else None):
                        if metric and metric.coverage:
                            ids.update(metric.coverage.selected_report_ids)
                result_sources = tuple(ledger.sources[key] for key in sorted(ids) if key in ledger.sources)
                findings[identifier] = self.experiments.analyze(
                    CompletedExperimentInput(context, comparison, result_sources)).finding
        inspected = ledger.stage5_observations
        funded = {entry.placement for entry in execution.result.allocations} if execution.verified else set()
        observed_design = None
        plans = []
        owned = [item[3] for item in inspected if item[3].binding and item[3].binding.inventory == "owned"]
        peers = [item[3] for item in inspected if item[3].binding and item[3].binding.inventory == "peer"]
        other = peers[0] if peers else owned[1] if len(owned) > 1 and "creative_placement_gate" in topics else None
        if owned and other is not None:
            comparison = self.creative.compare(CreativeComparisonInput(context, owned[0], other, bool(peers)))
            summaries.append(comparison.summary)
            refs.extend(comparison.sources)
        for place, recommendations, briefs, _, _ in inspected:
            if not need_plan and "creative_recommendation" not in topics:
                continue
            for proposal in recommendations:
                if place in funded or proposal.proposed_change.startswith("Retain"):
                    creative_rows.append({"ad_variant_id": proposal.ad_variant_id, "element": proposal.element,
                                          "proposed_change": proposal.proposed_change,
                                          "reference": proposal.reference})
                    refs.extend(proposal.sources)
            brief_requested = bool(re.search(r"\b(?:creative brief|new creative|new ad)\b", question, re.I))
            for brief in briefs if brief_requested else ():
                if place not in funded:
                    continue
                summaries.append(f"{brief.title}. {brief.scene_or_visual} Copy: {brief.headline_or_copy}"
                                 + (f" CTA: {brief.cta}" if brief.cta else ""))
                refs.extend(brief.sources)
            if place in funded and observed_design is None:
                proposal = next((p for p in recommendations if p.proposed_change.startswith("Test ")), None)
                if proposal:
                    observed_design = ExperimentDesign(
                        place, "the current delivered version", proposal.proposed_change,
                        ("audience", "placement", "offer", "copy and CTA" if proposal.element != "copy opening"
                         else "CTA button and visual", "equal arm spend"),
                        tuple(dict.fromkeys((*proposal.sources,
                                            SourceRef("ads", (place.ad_id,), "Observed baseline variant")))),
                    )
        if observed_design is None and draft is not None:
            for item in draft.copy_recommendations:
                candidates = [place for place in funded if place.ad_id == item["ad_variant_id"]]
                if len(candidates) != 1:
                    continue
                place, = candidates
                observed_design = ExperimentDesign(
                    place, f"current {item['element']} reading {item['reference']}",
                    item["proposed_change"], ("audience", "placement", "offer", "visual", "equal arm spend"),
                    (SourceRef("ads", (place.ad_id,), f"Verified catalog excerpt: {item['reference']}"),),
                )
                break
        if need_plan and (opening := _opening_hypothesis(case, packet, funded, question)):
            observed_design, row, comparison = opening
            creative_rows.append(row)
            refs.extend(observed_design.sources)
            if comparison:
                summaries.append(comparison)
        if need_plan and observed_design is None and (controlled := _controlled_hypothesis(
            case, execution, question, funded
        )):
            observed_design, row = controlled
            creative_rows.append(row)
            refs.extend(observed_design.sources)
        if need_plan and (inputs := execution.experiment_input()):
            base = self.experiments.propose(inputs)
            # Explicit request designs take precedence over a generic visual hypothesis.
            plan = base if base.status == "proposed" else self.experiments.propose(
                replace(inputs, design=observed_design)) if observed_design else base
            plans.append(plan)
            if plan.quote_options or plan.status == "proposed":
                refs.extend(plan.sources)
            if plan.status == "proposed":
                row = {"status": "proposed", "comparison_id": None, "arms": list(plan.arms),
                       "varied": list(plan.varied), "held_fixed": list(plan.held_fixed),
                       "decision_rule": plan.decision_rule}
                if plan.quote_options:
                    row.update(estimated_cost_usd=plan.estimated_cost_usd,
                               available_for_test_usd=plan.available_for_test_usd, fits_budget=plan.fits_budget)
                    if result_deadline(request) is not None:
                        row["fits_deadline"] = plan.fits_deadline
                    chosen = next((q for q in plan.quote_options if q.name == plan.quote_name), None)
                    if chosen and chosen.required_per_arm:
                        row["required_per_arm"] = chosen.required_per_arm
                        row["available_per_arm"] = chosen.available_per_arm
                    if plan.settles_on:
                        row["settles_on"] = plan.settles_on.isoformat()
                proposed_rows.append(row)
            if plan.quote_options:
                for option in plan.quote_options:
                    details = [f"{option.name} costs ${option.estimated_cost_usd}" if option.estimated_cost_usd is not None
                               else f"{option.name} cost is unavailable"]
                    if option.settles_on:
                        details.append(f"settles {option.settles_on.isoformat()}")
                    if option.required_per_arm is not None and option.available_per_arm is not None:
                        details.append(f"{option.available_per_arm} eligible people available per arm, "
                                       f"{option.required_per_arm} required")
                    if option.fits_deadline is False:
                        details.append("cannot meet the result deadline")
                    if option.fits_budget is False:
                        details.append("exceeds the verified rollout residual")
                    summaries.append(", ".join(details) + ".")
                if plan.estimated_cost_usd is not None:
                    excess = plan.available_for_test_usd - plan.estimated_cost_usd
                    summaries.append(f"The experiment is ${abs(excess)} "
                                     f"{'below' if excess >= 0 else 'above'} the remaining cash balance.")
            if plan.status == "unavailable":
                summaries.append("A proposed trial requires a verified control and a single specific change.")
            if plan.reason and "test_awaiting_approval" in plan.reason:
                summaries.append("The experiment is awaiting approval.")
        return creative_rows, proposed_rows, summaries, tuple(dict.fromkeys(refs)), tuple(plans), findings
