"""Host-owned inputs and results for the Stage 4 and Stage 5 services."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Literal, Protocol

from .comparisons import ComparisonEvidence
from .constraints import ConstraintPacket
from .evidence import SourceFile
from .media import AssetDescriptor, OriginalWindow
from .provenance import SourceRef
from .requests import CaseContext
from .relational import ScopeEvidence
from .tools import ComparisonSummary


@dataclass(frozen=True, order=True)
class Placement:
    scope_id: str
    ad_id: str

    def published_fields(self) -> dict:
        return {"ad_variant_id": self.ad_id, "scope": {"scope_id": self.scope_id}}


@dataclass(frozen=True)
class Allocation:
    placement: Placement
    amount_usd: Decimal

    def published_fields(self) -> dict:
        return {**self.placement.published_fields(), "allocation_usd": self.amount_usd}


@dataclass(frozen=True)
class ForecastInput:
    placement: Placement
    metric_name: str
    lower: Decimal | None
    upper: Decimal | None
    unit: str
    sources: tuple[SourceRef, ...]
    method: str


@dataclass(frozen=True)
class OptimizationInput:
    constraints: ConstraintPacket
    forecasts: tuple[ForecastInput, ...] = ()
    policy: "RolloutPolicy | None" = None
    comparisons: tuple[ComparisonEvidence, ...] = ()


@dataclass(frozen=True)
class RolloutPolicy:
    """Host-authorized interpretation of remaining rollout requirements."""

    goal: Literal["next_dollar", "total_outcomes", "total_net", "minimum_cost"] = "next_dollar"
    minimum_outcomes: int = 0
    minimum_spend_usd: Decimal = Decimal(0)
    maximum_placements: int | None = None
    excluded_placements: tuple[Placement, ...] = ()
    sources: tuple[SourceRef, ...] = ()
    scope_minimums_usd: tuple[tuple[str, Decimal], ...] = ()


@dataclass(frozen=True)
class PlacementProjection:
    placement: Placement
    qualifying_outcomes: Fraction
    secondary_numerator: Fraction | None
    secondary_denominator: Fraction | None
    net_value_usd: Fraction | None
    method: str
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True)
class BookingAssessment:
    option_id: str
    price_usd: Decimal
    projections: tuple[PlacementProjection, ...]
    exclusion_reason: str | None = None


@dataclass(frozen=True)
class CandidateExclusion:
    placement: Placement
    reason: str
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True)
class BindingConstraint:
    label: str
    placements: tuple[Placement, ...]
    sources: tuple[SourceRef, ...]
    slack: Fraction | None = None
    unit: str | None = None


@dataclass(frozen=True)
class OptimizationResult:
    status: Literal["verified", "infeasible", "unavailable"]
    allocations: tuple[Allocation, ...]
    unallocated_usd: Decimal
    binding_constraints: tuple[BindingConstraint, ...] = ()
    exclusions: tuple[CandidateExclusion, ...] = ()
    diagnostics: tuple[str, ...] = ()
    selections: tuple[tuple[str, int], ...] = ()
    projections: tuple[PlacementProjection, ...] = ()
    objective_value: Fraction | None = None
    objective_unit: str | None = None
    forecast_bounds: tuple[ForecastInput, ...] = ()
    proof: str | None = None
    constraint_slacks: tuple[BindingConstraint, ...] = ()
    booking_assessments: tuple[BookingAssessment, ...] = ()


class Optimizer(Protocol):
    def optimize(self, inputs: OptimizationInput) -> OptimizationResult: ...


@dataclass(frozen=True)
class InspectionInput:
    context: CaseContext
    placement: Placement
    delivery_id: str
    asset: AssetDescriptor
    source: SourceFile
    window: OriginalWindow | None = None
    inventory: Literal["owned", "peer"] = "owned"


@dataclass(frozen=True)
class Observation:
    detail: str
    method: str
    source: SourceRef
    original_timestamp_ms: int | None = None
    normalized_box: tuple[Decimal, Decimal, Decimal, Decimal] | None = None


@dataclass(frozen=True)
class InspectionResult:
    status: Literal["observed", "unavailable"]
    observations: tuple[Observation, ...] = ()
    reason: str | None = None
    binding: "InspectionBinding | None" = None


@dataclass(frozen=True)
class InspectionBinding:
    case_id: str
    ad_id: str
    scope: ScopeEvidence
    delivery_id: str
    inventory: Literal["owned", "peer"]
    delivered_on: date
    window: OriginalWindow | None
    benchmark_window: "BenchmarkWindow | None" = None


@dataclass(frozen=True)
class BenchmarkWindow:
    delivery_id: str
    qualifying_event: str
    measurement_definition: str
    start_on: date
    end_on: date
    source: SourceRef


@dataclass(frozen=True)
class CreativeComparisonInput:
    context: CaseContext
    left: InspectionResult
    right: InspectionResult
    peer_benchmark: bool = False


@dataclass(frozen=True)
class CreativeComparisonResult:
    comparable: bool | None
    summary: str
    sources: tuple[SourceRef, ...]


class CreativeService(Protocol):
    def inspect(self, inputs: InspectionInput) -> InspectionResult: ...
    def compare(self, inputs: CreativeComparisonInput) -> CreativeComparisonResult: ...


@dataclass(frozen=True)
class CompletedExperimentInput:
    context: CaseContext
    comparison: ComparisonSummary
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True)
class ExperimentFinding:
    finding: str
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True)
class ExperimentInput:
    constraints: ConstraintPacket
    rollout: OptimizationResult
    comparison: CompletedExperimentInput | None = None
    design: "ExperimentDesign | None" = None


@dataclass(frozen=True)
class ExperimentDesign:
    """One proposed change to an authorized baseline, supported by scoped evidence."""

    baseline: Placement
    observed_cue: str
    proposed_change: str
    held_fixed: tuple[str, ...]
    sources: tuple[SourceRef, ...]
    future_only: bool = False


@dataclass(frozen=True)
class ExperimentPlan:
    status: Literal["proposed", "unavailable"]
    arms: tuple[str, ...] = ()
    varied: tuple[str, ...] = ()
    held_fixed: tuple[str, ...] = ()
    decision_rule: str | None = None
    estimated_cost_usd: Decimal | None = None
    available_for_test_usd: Decimal | None = None
    fits_budget: bool | None = None
    fits_deadline: bool | None = None
    sources: tuple[SourceRef, ...] = ()
    reason: str | None = None
    quote_name: str | None = None
    settles_on: date | None = None
    quote_options: tuple["ExperimentQuoteOption", ...] = ()


@dataclass(frozen=True)
class ExperimentQuoteOption:
    name: str
    estimated_cost_usd: Decimal | None
    fits_budget: bool | None
    fits_deadline: bool | None
    settles_on: date | None
    required_per_arm: int | None
    available_per_arm: int | None
    sources: tuple[SourceRef, ...]
    reasons: tuple[str, ...]
    fits_enrollment: bool | None = None


class ExperimentService(Protocol):
    def analyze(self, inputs: CompletedExperimentInput) -> ExperimentFinding: ...
    def propose(self, inputs: ExperimentInput) -> ExperimentPlan: ...
