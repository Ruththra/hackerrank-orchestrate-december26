"""Cutoff-visible experiment assignments and independently reconstructed arms."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
import re

from .decision import CohortMetrics, MetricComparison, PoolingEvidence, calculate_cohort, compare_metrics
from .evidence import Database, EvidenceError, EvidenceErrorCode, EvidenceReader
from .guardrails import Guardrail, MetricView, evaluate_guardrail, metric_status, report_timings
from .relational import ScopeEvidence, _day
from .requests import CaseRegistry
from .temporal import DeliverySnapshots, SelectedCaseEvidence


class ArmRole(StrEnum):
    CONTROL = "control"
    TREATMENT = "treatment"


@dataclass(frozen=True)
class Assignment:
    comparison_id: str
    arm_id: str
    delivery_id: str
    ad_id: str
    scope: ScopeEvidence
    reported_on: date
    assignment_method: str
    changed_element: str
    held_fixed: str

    @property
    def identity(self) -> tuple[str, str, str]:
        return self.comparison_id, self.arm_id, self.delivery_id


@dataclass(frozen=True)
class ArmEvidence:
    comparison_id: str
    arm_id: str
    role: ArmRole | None
    assignments: tuple[Assignment, ...]
    deliveries: tuple[DeliverySnapshots, ...]
    performance: CohortMetrics | None
    primary: MetricView | None
    secondary: Guardrail | None
    issues: tuple[str, ...]


@dataclass(frozen=True)
class ComparisonEvidence:
    comparison_id: str
    arms: tuple[ArmEvidence, ...]
    issues: tuple[str, ...]
    exposure_basis: str | None
    primary_difference: MetricComparison | None
    secondary_difference: MetricComparison | None


_ASSIGNMENTS = """
WITH local_deliveries AS (
    SELECT d.delivery_id FROM delivery_report.delivery_report d
    JOIN case_scopes.case_scopes s ON s.scope_id = d.scope_id
    JOIN main.ads a ON a.ad_id = d.ad_id
    WHERE s.case_id = :case_id AND a.campaign_id = :campaign_id
      AND a.ad_source = 'campaign' AND d.delivery_date <= :cutoff
), local_comparisons AS (
    SELECT DISTINCT t.comparison_id FROM ab_tests.ab_tests t
    JOIN local_deliveries d ON d.delivery_id = t.delivery_id
    WHERE t.reported_on <= :cutoff AND (:comparison_id IS NULL OR t.comparison_id = :comparison_id)
)
SELECT t.*, EXISTS (
    SELECT 1 FROM ab_tests.ab_tests other
    WHERE other.comparison_id = t.comparison_id AND other.reported_on <= :cutoff
      AND other.delivery_id NOT IN (SELECT delivery_id FROM local_deliveries)
) AS incomplete
FROM ab_tests.ab_tests t
JOIN local_comparisons c ON c.comparison_id = t.comparison_id
JOIN local_deliveries d ON d.delivery_id = t.delivery_id
WHERE t.reported_on <= :cutoff
ORDER BY t.comparison_id, t.arm_id, t.delivery_id
"""
_ROSTER = (
    "the independent post-flight roster reconciliation found one eligible assignment per subject across both arms. "
    "the second treatment batch was preassigned on the same roster, with disjoint subjects. "
    "the event export used distinct eligible keys across the entire experiment."
)
_SIGNED = (
    "owner-signed pilot audit. eligibility was established before randomization. "
    "subjects were assigned to mutually exclusive arms; the settlement counted each eligible event once."
)
_RANDOM_CONTROL = re.compile(r"drew its control group at random from “([^”]+)”", re.I)
_RANDOM_TREATMENT = re.compile(r"received a randomized share of “([^”]+)”", re.I)
_CONTROL = re.compile(r"main control delivery|drew its control group at random|this is the [^.]+ control (?:in|for)\b", re.I)
_TREATMENT = re.compile(
    r"(?:first|second) treatment delivery|refill delivery under the treatment label|received a randomized share"
    r"|this is the [^.]+ treatment (?:in|for)\b", re.I
)
_MULTI = re.compile(r"second treatment batch|multiple deliveries|both treatment batches|refill (?:block|delivery)", re.I)
_RISKS = re.compile(
    r"cannot clear|unlinked roster|repeat shoppers|opt-in|audience expansion|still open|no cross-list|confound", re.I
)


def _roles(assignment: Assignment) -> set[ArmRole]:
    text = f"{assignment.assignment_method} {assignment.changed_element}"
    roles = set()
    if _CONTROL.search(text):
        roles.add(ArmRole.CONTROL)
    if _TREATMENT.search(text):
        roles.add(ArmRole.TREATMENT)
    return roles


def _dimensions(scope: ScopeEvidence) -> tuple:
    return (scope.country, scope.region, scope.audience, scope.language, scope.platform,
            scope.channel, scope.device, scope.os, scope.age_band)


def _exposure(arms: tuple[ArmEvidence, ...], roster: bool) -> str | None:
    assignments = tuple(a for arm in arms for a in arm.assignments)
    if (
        len(arms) != 2 or any(arm.performance is None or arm.issues for arm in arms)
        or len({_dimensions(a.scope) for a in assignments}) != 1
        or len({tuple(sorted({d.delivery.delivery_date for d in arm.deliveries})) for arm in arms}) != 1
        or any(_RISKS.search(a.assignment_method) for a in assignments)
    ):
        return None
    if roster:
        return "reconciled_disjoint_roster"
    if all(_SIGNED in a.assignment_method.casefold() for a in assignments):
        return "signed_randomized_assignment"
    if all(len(arm.assignments) == 1 for arm in arms):
        control = next((arm for arm in arms if arm.role is ArmRole.CONTROL), None)
        treatment = next((arm for arm in arms if arm.role is ArmRole.TREATMENT), None)
        if control and treatment:
            first = _RANDOM_CONTROL.search(control.assignments[0].assignment_method)
            second = _RANDOM_TREATMENT.search(treatment.assignments[0].assignment_method)
            if first and second and first[1] == second[1]:
                return "matched_randomized_population"
    return None


def _difference(arms: tuple[ArmEvidence, ...], family: str) -> MetricComparison | None:
    control = next((arm for arm in arms if arm.role is ArmRole.CONTROL), None)
    treatment = next((arm for arm in arms if arm.role is ArmRole.TREATMENT), None)
    if control is None or treatment is None:
        return None
    left, right = getattr(control.performance, family), getattr(treatment.performance, family)
    if family == "primary" and left.unit in ("count", "USD"):
        if (left.coverage.included_spend_usd != right.coverage.included_spend_usd
                or not all("total arm spend" in a.held_fixed.casefold()
                           for arm in arms for a in arm.assignments)):
            return None
    try:
        return compare_metrics(left, right, comparable_exposure_ref=control.comparison_id)
    except ValueError:
        return None


class ComparisonReader:
    """Resolve exact comparison membership on the case's existing read-only run."""

    def __init__(self, reader: EvidenceReader, registry: CaseRegistry) -> None:
        self._reader = reader
        self._registry = registry

    def retrieve(
        self, evidence: SelectedCaseEvidence, *, comparison_id: str | None = None,
    ) -> tuple[ComparisonEvidence, ...]:
        if not isinstance(evidence, SelectedCaseEvidence):
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected selected owned evidence")
        request = evidence.context.request
        if self._registry.case(request.case_id) is not evidence.context:
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected this run's case context")
        rows = self._reader.query(_ASSIGNMENTS, {
            "case_id": request.case_id, "campaign_id": request.campaign_id,
            "cutoff": request.as_of.isoformat(), "comparison_id": comparison_id,
        })
        by_delivery = {d.delivery.delivery_id: d for d in evidence.deliveries}
        scopes = {s.scope_id: s for s in evidence.scopes}
        groups = defaultdict(list)
        for row in rows:
            groups[row["comparison_id"]].append(row)

        result = []
        for identifier, records in groups.items():
            assignments = defaultdict(list)
            issues = []
            if any(row["incomplete"] for row in records):
                issues.append("incomplete_owned_membership")
            if any(n > 1 for n in Counter(row["delivery_id"] for row in records).values()):
                issues.append("duplicated_or_conflicting_delivery_assignment")
            for row in records:
                snapshot = by_delivery.get(row["delivery_id"])
                if snapshot is None or snapshot.delivery.scope_id not in scopes:
                    issues.append("missing_owned_delivery")
                    continue
                d = snapshot.delivery
                reported = _day(row["reported_on"], Database.AB_TESTS, identifier)
                if reported < d.delivery_date:
                    issues.append("assignment_publication_precedes_delivery")
                assignments[row["arm_id"]].append(Assignment(
                    identifier, row["arm_id"], d.delivery_id, d.ad_id, scopes[d.scope_id], reported,
                    row["assignment_method"], row["changed_element"], row["held_fixed"],
                ))
            if len(assignments) != 2:
                issues.append("expected_two_visible_arms")
            roster = (
                not issues and any(len(arm) > 1 for arm in assignments.values())
                and all(_ROSTER in a.assignment_method.casefold() for arm in assignments.values() for a in arm)
                and all(len(arm) > 1 for arm in assignments.values()
                        if any(_MULTI.search(a.assignment_method) and _TREATMENT.search(a.assignment_method)
                               for a in arm))
            )
            arms = tuple(self._arm(evidence, by_delivery, tuple(arm), roster) for arm in assignments.values())
            if any(arm.issues for arm in arms):
                issues.append("arm_evidence_unresolved")
            exposure = _exposure(arms, roster) if not issues else None
            primary = _difference(arms, "primary") if exposure else None
            secondary = _difference(arms, "secondary") if exposure else None
            if exposure is None:
                issues.append("comparable_exposure_unverified")
            elif primary is None or secondary is None:
                issues.append("one_or_more_metric_differences_unavailable")
            result.append(ComparisonEvidence(identifier, arms, tuple(dict.fromkeys(issues)), exposure, primary, secondary))
        return tuple(result)

    @staticmethod
    def _arm(evidence, by_delivery, assignments, roster) -> ArmEvidence:
        first = assignments[0]
        deliveries = tuple(by_delivery[a.delivery_id] for a in assignments)
        ids = tuple(d.delivery.delivery_id for d in deliveries)
        roles = set().union(*(_roles(a) for a in assignments))
        role = next(iter(roles)) if len(roles) == 1 else None
        issues = []
        if len(roles) > 1:
            issues.append("conflicting_arm_roles")
        if len(ids) == 1 and role is ArmRole.TREATMENT and any(
            _MULTI.search(a.assignment_method) for a in assignments
        ):
            issues.append("additional_treatment_members_unverified")
        if len(ids) > 1 and not roster:
            issues.append("unverified_disjoint_cohorts")
        performance = primary = secondary = None
        if len({a.ad_id for a in assignments}) != 1 or len(ids) != len(set(ids)):
            issues.append("mixed_creatives_or_duplicate_arm_members")
        else:
            proof = PoolingEvidence(
                evidence.context.request.case_id, first.ad_id, ids, first.comparison_id, True,
            ) if roster and len(ids) > 1 else None
            performance = calculate_cohort(evidence, ids, pooling=proof)
            primary = metric_status(performance.primary, report_timings(performance.primary, by_delivery, "outcome"))
            secondary = evaluate_guardrail(
                performance.secondary, evidence.context, report_timings(performance.secondary, by_delivery, "secondary")
            )
        return ArmEvidence(first.comparison_id, first.arm_id, role, assignments, deliveries, performance,
                           primary, secondary, tuple(issues))
