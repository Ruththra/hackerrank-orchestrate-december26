"""Structured drafts and independent materialization of the published row."""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
import re
from string import ascii_lowercase

from .decision import remaining_budget
from .model_tools import PAIR, TAXONOMY, TEXT, array, object_schema
from .provenance import SourceRef, exact_json
from .requests import CaseContext
from .services import Allocation, Placement
from .tools import ArmSummary, ComparisonSummary, ToolName, ToolResult

CSV_HEADER = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)
_RECORD_ID = re.compile(
    r"\b(?:ad|scope|delivery|arm|ab-test|ad-limit|outcome-report|secondary-report|video-segment-report|"
    r"case|campaign|cmp|req)_[0-9]+\b", re.I,
)
_NUMBER_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty "
    "forty fifty sixty seventy eighty ninety hundred thousand million billion"
).split()
_NUMBER_WORD = re.compile(r"\b(?:" + "|".join(_NUMBER_WORDS) + r")\b", re.I)


def _summary_pattern() -> str:
    """Compile the number-word boundary without lookahead, which Fireworks may ignore."""
    def word(suffixes: tuple[str, ...], root: bool = False) -> str:
        initials = sorted({suffix[0] for suffix in suffixes if suffix})
        other = "".join(letter for letter in ascii_lowercase if letter not in initials)
        options = [f"[{other}{other.upper()}][A-Za-z]*"]
        for letter in initials:
            rest = tuple(suffix[1:] for suffix in suffixes if suffix.startswith(letter))
            options.append(f"[{letter}{letter.upper()}]" + word(rest))
        if not root and "" not in suffixes:
            options.append("")
        return "(?:" + "|".join(options) + ")"

    allowed = word(tuple(_NUMBER_WORDS), root=True)
    delimiter = "[^A-Za-z0-9_]"
    return f"^{delimiter}*{allowed}(?:{delimiter}+{allowed})*{delimiter}*$"


FIREWORKS_SUMMARY_PATTERN = _summary_pattern()


class Resolution(StrEnum):
    ANSWERED = "answered"
    UNSUPPORTED = "unsupported"
    STAGE4 = "requires_stage4"
    STAGE5 = "requires_stage5"


ANSWER = object_schema(
    requirement={"type": "integer"},
    status={"type": "string", "enum": [value.value for value in Resolution]},
    summary=TEXT, source_ids=array(TEXT), fact_paths=array(TEXT),
)
EXCLUSION = object_schema(
    placement=PAIR,
    reason={"type": "string", "enum": ["ineligible", "guardrail_failed", "guardrail_unknown",
                                       "minimum_outcomes_failed", "zero_ceiling", "eligibility_unresolved"]},
)
COPY = object_schema(
    ad_id=TEXT, element={"type": "string", "enum": ["copy", "headline", "cta"]},
    reference=TEXT, proposed_change=TEXT,
)
DRAFT_SCHEMA = object_schema(
    answers=array(ANSWER), decision_metrics=array(PAIR), excluded_candidates=array(EXCLUSION),
    analyzed_comparisons=array(TEXT), copy_recommendations=array(COPY),
)

_STAGE4 = frozenset((
    "rollout_guardrail", "shared_cap", "market_split", "exclusive_net_value_reservation",
    "indivisible_count_booking", "dated_unit_terms", "overlapping_fixed_options", "forecast_uncertainty",
    "worst_case_authorization", "minimum_confirmed_evidence",
))
_STAGE5 = frozenset(("creative_placement_gate", "creative_recommendation", "priced_test", "unpriced_test"))
_ROUTES = {
    "observed_comparison": (ToolName.COMPARISONS,),
    "benchmark_comparability": (ToolName.PEERS, ToolName.SNAPSHOTS),
    "creative_placement_gate": (ToolName.CREATIVE, ToolName.SEGMENTS),
    "creative_recommendation": (ToolName.CREATIVE,),
    "funnel_reconciliation": (ToolName.SNAPSHOTS, ToolName.METRICS),
    "minimum_confirmed_evidence": (ToolName.GUARDRAILS,),
    "shared_cap": (ToolName.CONSTRAINTS,),
    "exclusive_net_value_reservation": (ToolName.CONSTRAINTS,),
    "indivisible_count_booking": (ToolName.CONSTRAINTS,),
    "dated_unit_terms": (ToolName.CONSTRAINTS, ToolName.METRICS),
    "overlapping_fixed_options": (ToolName.CONSTRAINTS,),
    "worst_case_authorization": (ToolName.GUARDRAILS,),
    "profitability": (ToolName.METRICS,),
    "sensitivity": (ToolName.METRICS, ToolName.GUARDRAILS),
    "aggregate_metrics": (ToolName.METRICS,),
    "market_split": (ToolName.CONSTRAINTS,),
}


@dataclass(frozen=True)
class Requirement:
    topic: str
    question: str


@dataclass(frozen=True)
class Answer:
    requirement: int
    status: Resolution
    summary: str
    source_ids: tuple[str, ...]
    fact_paths: tuple[str, ...]


@dataclass(frozen=True)
class Draft:
    answers: tuple[Answer, ...]
    metrics: tuple[Placement, ...]
    exclusions: tuple[tuple[Placement, str], ...]
    comparisons: tuple[str, ...]
    copy_recommendations: tuple[dict, ...]


@dataclass(frozen=True)
class Decision:
    case_id: str
    allocations: tuple[Allocation, ...]
    unallocated_budget_usd: Decimal
    decision_metrics: tuple[dict, ...]
    creative_recommendations: tuple[dict, ...]
    comparisons: tuple[dict, ...]
    evidence_refs: tuple[dict, ...]
    rationale: str

    def csv_record(self) -> dict[str, str]:
        return dict(zip(CSV_HEADER, (
            self.case_id, exact_json(tuple(item.published_fields() for item in self.allocations)),
            exact_json(self.unallocated_budget_usd), exact_json(self.decision_metrics),
            exact_json(self.creative_recommendations), exact_json(self.comparisons),
            exact_json(self.evidence_refs), self.rationale,
        ), strict=True))


@dataclass(frozen=True)
class Preview:
    result: ToolResult
    data: dict


@dataclass(frozen=True)
class VerifiedFact:
    label: str
    value: Decimal | int
    unit: str | None
    anchor: str | None

    def render(self) -> str:
        where = f" for {self.anchor}" if self.anchor else ""
        unit = f" {self.unit}" if self.unit and self.unit != "count" else ""
        return f"{self.label}{where} = {self.value}{unit}"


class Ledger:
    """Accepted previews only. Oversized, rejected and failed reads grant no citation rights."""

    def __init__(self):
        self.previews: dict[str, Preview] = {}
        self.sources: dict[str, SourceRef] = {}
        self.guards = {}
        self.constraints = {}
        self.comparisons = {}
        self.creatives = {}
        self.row_sources = {}
        self.rollout = None
        self.stage5_observations = []
        self.stage5_creative = ()
        self.stage5_comparisons = ()
        self.stage5_summaries = ()
        self.stage5_sources = ()
        self.stage5_findings = {}

    def add(self, key: str, preview: Preview):
        self.previews[key] = preview
        result = preview.result
        for ref in result.sources:
            self.sources.setdefault(ref.source_id, ref)
        if result.tool is ToolName.CREATIVE:
            self.creatives[result.data.ad_id] = result.data
        if result.tool is ToolName.COMPARISONS:
            self.comparisons.update((item.comparison_id, item) for item in result.data.items)
        if result.tool is ToolName.GUARDRAILS:
            for item in result.data.items:
                place = Placement(item.scope_id, item.ad_id)
                self.guards[place] = item.validation
                self.row_sources[place] = _metric_sources(place, item.validation)
        if result.tool is ToolName.CONSTRAINTS:
            self.constraints.update((Placement(item.scope.scope_id, item.ad_id), item)
                                    for item in result.data.items)

    def add_rollout(self, execution, requirements):
        self.rollout = execution
        self.interpreted_topics = tuple(requirement.topic for requirement in requirements)
        for ref in execution.sources():
            self.sources.setdefault(ref.source_id, ref)
        funded = {entry.placement for entry in execution.result.allocations} if execution.verified else set()
        for item in execution.inputs.constraints.placements:
            place = Placement(item.scope.scope_id, item.ad_id)
            if place in funded and item.validation is not None:
                self.guards.setdefault(place, item.validation)
                self.row_sources.setdefault(place, _metric_sources(place, item.validation))

    def host_answers(self, topic):
        if self.rollout is None:
            return False
        return topic in _STAGE4 - {"forecast_uncertainty"} or (
            topic == "profitability" and bool(self.rollout.result.booking_assessments)
        ) or (topic == "sensitivity" and self.rollout.tolerance() is not None)

    def fact(self, path: str, sources: tuple[str, ...]) -> VerifiedFact:
        root, *parts = path.split(".")
        preview = self.previews[root]
        if not parts or parts[0] in ("page", "source_ids") or not set(sources).intersection(preview.data["source_ids"]):
            raise ValueError("fact needs a citation from its result")
        value = preview.data
        lineage = set()
        anchor = None
        unit = None
        label = parts[-1]
        for part in parts:
            if isinstance(value, list) and re.fullmatch(r"[0-9]{1,3}", part):
                value = value[int(part)]
            elif isinstance(value, dict):
                if part == "selected" and value.get("availability") != "observed":
                    raise ValueError("unsettled report is not a numeric fact")
                if part == "value" and value.get("status") not in (None, "confirmed", "projected"):
                    raise ValueError("unavailable metric is not a numeric fact")
                for key in ("reports", "deliveries", "outcome_reports", "secondary_reports"):
                    linked = value.get(key)
                    if isinstance(linked, list):
                        lineage.update(item for item in linked if isinstance(item, str))
                for key in ("ad_id", "scope_id", "report_id", "delivery_id", "comparison_id", "source_id"):
                    linked = value.get(key)
                    if isinstance(linked, str):
                        lineage.add(linked)
                        if key != "source_id":
                            anchor = linked
                if part == "value":
                    label = value.get("name", label)
                    unit = value.get("unit")
                value = value[part]
            else:
                raise ValueError("fact path is invalid")
        if type(value) not in (int, Decimal) or isinstance(value, Decimal) and not value.is_finite():
            raise ValueError("fact path must select a finite numeric scalar")
        if lineage and not set(sources).intersection(lineage):
            raise ValueError("fact needs a citation from its own placement or record")
        return VerifiedFact(label.replace("_", " "), value, unit, anchor)

    def net_media_market_order(self, context: CaseContext) -> tuple[dict, ...]:
        if not requests_net_media_market_order(context):
            return ()
        best = {}
        complete_scopes = set()
        for ref, preview in self.previews.items():
            result = preview.result
            if result.tool is not ToolName.METRICS:
                continue
            scope_id = result.arguments.get("scope_id")
            if (scope_id and "ad_id" not in result.arguments and result.page
                    and result.page.offset == 0 and result.page.next_offset is None):
                complete_scopes.add(scope_id)
            for index, row in enumerate(result.data.items):
                place = Placement(row.scope_id, row.ad_id)
                terms = self.constraints.get(place)
                guard = self.guards.get(place)
                metric = row.performance.metrics.get("net_per_media_dollar")
                if (not terms or terms.eligibility != "eligible" or not guard
                        or guard.secondary.meets_limit is not True or not metric or not metric.ratio
                        or preview.data["items"][index]["metrics"]["net_per_media_dollar"]["status"] != "confirmed"):
                    continue
                key = (metric.ratio.exact, row.ad_id)
                current = best.get(place.scope_id)
                if current is None or key > current[0]:
                    best[place.scope_id] = (key, {
                        "scope_id": place.scope_id, "ad_id": place.ad_id, "market": terms.scope.region,
                        "net_per_media_dollar": preview.data["items"][index]["metrics"]["net_per_media_dollar"]["value"],
                        "fact_path": f"{ref}.items.{index}.metrics.net_per_media_dollar.value",
                        "source_ids": self.row_sources[place],
                    })
        if len(best) < 2 or complete_scopes != {place.scope_id for place, terms in self.constraints.items()
                                               if terms.eligibility == "eligible"}:
            return ()
        return tuple(entry for _, entry in sorted(best.values(), key=lambda item: item[0], reverse=True))


def requests_net_media_market_order(context: CaseContext) -> bool:
    question = context.request.question
    return (context.request.objective == "net_value"
            and bool(re.search(r"\bper\s+(?:media\s+)?dollar\b", question, re.I))
            and bool(re.search(r"\border\s+in\s+which\s+to\s+(?:reserve|book)\b", question, re.I)))


def _metric_sources(placement, validation) -> tuple[str, ...]:
    sources = {placement.ad_id, placement.scope_id}
    for metric in (validation.primary, validation.secondary.metric):
        if metric.coverage:
            sources.update(metric.coverage.selected_report_ids)
            sources.update(metric.coverage.all_delivery_ids)
    sources.update(validation.secondary.source_ids)
    return tuple(sorted(sources))


def _object(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise ValueError("expected exactly the schema fields")


def _list(value, max_size=48):
    if type(value) is not list or len(value) > max_size:
        raise ValueError("expected a bounded array")
    return value


def _text(value, max_size=600):
    if type(value) is not str or not value.strip() or len(value) > max_size:
        raise ValueError("expected concise nonempty text")
    return value.strip()


def _string_array(value, max_size=20):
    return tuple(_text(item, 220) for item in _list(value, max_size))


def interpret(value: object, context: CaseContext) -> tuple[Requirement, ...]:
    _object(value, ("requirements",))
    rows = _list(value["requirements"], 18)
    if not rows:
        raise ValueError("record at least one explicit deliverable")
    requirements = []
    question = " ".join(context.request.question.split()).casefold()
    for row in rows:
        _object(row, ("topic", "question"))
        excerpt = _text(row["question"], 1100)
        if row["topic"] not in TAXONOMY or len(excerpt) < 8 or " ".join(excerpt.split()).casefold() not in question:
            raise ValueError("each topic needs a verbatim excerpt from the case question")
        requirements.append(Requirement(row["topic"], excerpt))
    if len(set(requirements)) != len(requirements):
        raise ValueError("duplicate interpreted requirement")
    return tuple(requirements)


def _prose(value, allowed_sources, context):
    summary = _text(value)
    allowed_ids = {*allowed_sources, context.request.case_id, context.request.campaign_id}
    identifiers = _RECORD_ID.findall(summary)
    if not set(identifiers).issubset(allowed_ids):
        raise ValueError("prose contains an unauthorized record identifier")
    for identifier in identifiers:
        summary = summary.replace(identifier, "")
    if any(character.isdecimal() for character in summary) or _NUMBER_WORD.search(summary):
        raise ValueError("put numeric claims in verified fact_paths")
    return value.strip()


def _answers(rows, requirements, ledger, context, *, complete=True):
    answers = []
    for row in _list(rows, 18):
        _object(row, ANSWER["required"])
        index = row["requirement"]
        if type(index) is not int or not 1 <= index <= len(requirements):
            raise ValueError("answer references an unknown requirement")
        topic = requirements[index - 1].topic
        if row["status"] not in tuple(Resolution):
            raise ValueError("unknown answer status")
        status = Resolution(row["status"])
        if ledger.host_answers(topic):
            if type(row["summary"]) is not str or type(row["source_ids"]) is not list or type(row["fact_paths"]) is not list:
                raise ValueError("invalid answer field types")
            refs = ledger.rollout.preview()["source_ids"]
            answers.append(Answer(index, Resolution.ANSWERED if ledger.rollout.verified else Resolution.UNSUPPORTED,
                                  "The host evaluated the rollout against its evidence.", tuple(refs[:2]), ()))
            continue
        ids = _string_array(row["source_ids"])
        if len(set(ids)) != len(ids) or set(ids) - ledger.sources.keys():
            raise ValueError("answer has duplicate or unauthorized source IDs")
        if status is Resolution.STAGE4 and topic not in _STAGE4 or status is Resolution.STAGE5 and topic not in _STAGE5:
            raise ValueError("service deferral does not match the requirement")
        if status is Resolution.ANSWERED:
            if not ids:
                raise ValueError("answered requirements need visible sources")
            if topic in _STAGE5:
                if topic != "creative_recommendation" or not any(
                    ledger.sources[source].source == "ads" and source in ledger.creatives for source in ids
                ):
                    raise ValueError(f"answer {index}: use requires_stage5 with empty source_ids and fact_paths")
            routes = _ROUTES.get(topic, ())
            host_supported = (ledger.rollout is not None and topic in _STAGE4 and
                              set(ids).intersection(ref.source_id for ref in ledger.rollout.sources()))
            if routes and not host_supported and not any(
                preview.result.tool in routes and set(ids).intersection(preview.data["source_ids"])
                for preview in ledger.previews.values()
            ):
                raise ValueError(f"answer {index} needs relevant evidence or must be unsupported")
        paths = _string_array(row["fact_paths"], 10)
        if len(set(paths)) != len(paths):
            raise ValueError("duplicated fact path")
        if status is Resolution.ANSWERED and topic == "sensitivity":
            _check_tolerance(requirements[index - 1], paths, ledger, context)
        for path in paths:
            try:
                ledger.fact(path, ids)
            except (KeyError, IndexError, ValueError):
                raise ValueError(f"answer {index} needs a verified fact path and a citation from its own row") from None
        try:
            summary = _prose(row["summary"], ids, context)
        except ValueError as error:
            raise ValueError(f"answer {index} summary: {error}") from None
        answers.append(Answer(index, status, summary, ids, paths))
    if complete and sorted(item.requirement for item in answers) != list(range(1, len(requirements) + 1)):
        raise ValueError("answer every interpreted requirement exactly once")
    return tuple(sorted(answers, key=lambda answer: answer.requirement))


def _check_tolerance(requirement, paths, ledger, context) -> None:
    if not re.search(r"\b(?:tolerat\w*|permissible|allowable)\b", requirement.question, re.I):
        return
    boundaries = {path for path in paths if path.endswith(".fixed_denominator_event_boundary")}
    if not boundaries:
        raise ValueError("an event tolerance answer needs the verified fixed denominator event boundary")
    if context.request.objective != "max_confirmed_outcomes" or not re.search(
        r"\b(?:most|highest|largest)\s+(?:eligible|confirmed|qualifying|net|fulfilled|credited)\b",
        context.request.question, re.I,
    ):
        return
    owned_scopes = {p.scope_id for p, terms in ledger.constraints.items() if terms.eligibility == "eligible"}
    if len(owned_scopes) != 1:
        return
    scope_id, = owned_scopes
    for path in boundaries:
        match = re.fullmatch(r"(r[0-9]+)\.items\.([0-9]{1,3})\.fixed_denominator_event_boundary", path)
        if not match:
            raise ValueError("cite the event tolerance from eligible scope " + scope_id)
        preview = ledger.previews.get(match[1])
        rows = preview.data.get("items", []) if preview and preview.result.tool is ToolName.METRICS else []
        if int(match[2]) >= len(rows) or rows[int(match[2])]["scope_id"] != scope_id:
            raise ValueError("cite the event tolerance from eligible scope " + scope_id)
    for ref, preview in ledger.previews.items():
        result = preview.result
        if (result.tool is not ToolName.METRICS or result.arguments.get("scope_id") != scope_id
                or "ad_id" in result.arguments or result.page is None or result.page.offset
                or result.page.next_offset is not None):
            continue
        confirmed = [
            (position, row["metrics"]["max_confirmed_outcomes"]["value"])
            for position, row in enumerate(preview.data["items"])
            if row["metrics"]["max_confirmed_outcomes"]["status"] == "confirmed"
            and (terms := ledger.constraints.get(Placement(scope_id, row["ad_id"]))) is not None
            and terms.eligibility == "eligible"
        ]
        if confirmed:
            highest = max(count for _, count in confirmed)
            leaders = {f"{ref}.items.{position}.fixed_denominator_event_boundary"
                       for position, count in confirmed if count == highest}
            if not boundaries.intersection(leaders):
                raise ValueError("use the tolerance boundary for the eligible cohort with most confirmed outcomes")


def _placement(obj):
    _object(obj, PAIR["required"])
    return Placement(_text(obj["scope_id"], 40), _text(obj["ad_id"], 40))


def _metrics(rows, ledger):
    selected = tuple(_placement(item) for item in _list(rows))
    if len(set(selected)) != len(selected) or set(selected) - ledger.guards.keys():
        raise ValueError("metric placement requires unique retrieved guardrail evidence")
    if ledger.guards and not selected and ledger.rollout is None:
        raise ValueError("select decision-relevant guardrail rows")
    return selected


def exclusion_reasons(place, ledger) -> tuple[str, ...]:
    guard = ledger.guards.get(place)
    constraint = ledger.constraints.get(place)
    evidence = {
        "ineligible": constraint and constraint.eligibility == "ineligible",
        "eligibility_unresolved": constraint and constraint.eligibility == "unresolved",
        "zero_ceiling": constraint and constraint.local_ceiling_usd == 0,
        "guardrail_failed": guard and guard.secondary.meets_limit is False,
        "guardrail_unknown": guard and guard.secondary.meets_limit is None,
        "minimum_outcomes_failed": guard and guard.minimum_outcomes and guard.minimum_outcomes.verdict == "FAIL",
    }
    return tuple(reason for reason, supported in evidence.items() if supported)


def _exclusions(rows, ledger):
    exclusions = []
    for row in _list(rows):
        _object(row, EXCLUSION["required"])
        place = _placement(row["placement"])
        reason = _text(row["reason"], 50)
        if reason not in exclusion_reasons(place, ledger):
            raise ValueError("candidate exclusion conflicts with retrieved evidence")
        exclusions.append((place, reason))
    if len(set(exclusions)) != len(exclusions):
        raise ValueError("duplicate candidate exclusion")
    return tuple(exclusions)


def _comparisons(rows, ledger):
    selected = _string_array(rows)
    if len(set(selected)) != len(selected) or set(selected) - ledger.comparisons.keys():
        raise ValueError("comparison requires a unique retrieved comparison ID")
    membership_errors = {"incomplete_owned_membership", "duplicated_or_conflicting_delivery_assignment",
                         "missing_owned_delivery", "assignment_publication_precedes_delivery"}
    if any(len(ledger.comparisons[item].arms) != 2 or membership_errors.intersection(ledger.comparisons[item].issues)
           for item in selected):
        raise ValueError("analyzed comparison requires both visible arms")
    return selected


def _copy(rows, ledger, context):
    output = []
    for row in _list(rows, 12):
        _object(row, COPY["required"])
        ad = ledger.creatives.get(_text(row["ad_id"], 40))
        element = _text(row["element"], 20)
        reference = _text(row["reference"], 320)
        if ad is None or element not in ("copy", "headline", "cta") or reference not in (getattr(ad, element) or ""):
            raise ValueError("Use [] or cite verbatim retrieved copy, headline or CTA")
        output.append({"ad_variant_id": ad.ad_id, "element": element, "reference": reference,
                       "proposed_change": _prose(row["proposed_change"], (ad.ad_id,), context)})
    return tuple(output)


def validate_draft(obj, requirements, ledger, context) -> tuple[Draft | None, dict[str, str]]:
    try:
        _object(obj, DRAFT_SCHEMA["required"])
    except ValueError as exc:
        return None, {"draft": str(exc)}
    checks = {
        "answers": lambda rows: _answers(rows, requirements, ledger, context),
        "decision_metrics": lambda rows: _metrics(rows, ledger),
        "excluded_candidates": lambda rows: _exclusions(rows, ledger),
        "analyzed_comparisons": lambda rows: _comparisons(rows, ledger),
        "copy_recommendations": lambda rows: _copy(rows, ledger, context),
    }
    passed, errors = {}, {}
    for field, check in checks.items():
        try:
            passed[field] = check(obj[field])
        except (TypeError, ValueError) as exc:
            errors[field] = str(exc) if type(exc) is ValueError and len(str(exc)) < 100 else "invalid field type"
    if "answers" not in errors and "analyzed_comparisons" not in errors and any(
        requirements[item.requirement - 1].topic == "observed_comparison" and item.status == Resolution.ANSWERED
        for item in passed["answers"]
    ) and not passed["analyzed_comparisons"]:
        errors["analyzed_comparisons"] = "answered completed comparisons require a published finding"
    return (None, errors) if errors else (Draft(*passed.values()), {})


def salvage_stage5_draft(proposed, requirements, ledger, context):
    """Preserve verified draft claims and mark unrecoverable claims explicitly."""
    if type(proposed) is not dict or not isinstance(proposed.get("answers"), list):
        return None, ()
    recovered = {}
    duplicates = set()
    for row in proposed["answers"]:
        if type(row) is not dict or type(index := row.get("requirement")) is not int:
            continue
        if not 1 <= index <= len(requirements):
            continue
        if index in recovered:
            duplicates.add(index)
            continue
        try:
            _answers([row], requirements, ledger, context, complete=False)
        except (TypeError, ValueError):
            continue
        recovered[index] = row
    for index in duplicates:
        recovered.pop(index, None)
    if not recovered and (
        not any(type(row) is dict and type(row.get("requirement")) is int
                and 1 <= row["requirement"] <= len(requirements) for row in proposed["answers"])
        or not any(preview.result.tool != ToolName.REQUEST for preview in ledger.previews.values())
    ):
        return None, ()
    sections = {}
    for field, check in (
        ("decision_metrics", lambda rows: _metrics(rows, ledger)),
        ("excluded_candidates", lambda rows: _exclusions(rows, ledger)),
        ("analyzed_comparisons", lambda rows: _comparisons(rows, ledger)),
        ("copy_recommendations", lambda rows: _copy(rows, ledger, context)),
    ):
        original = proposed.get(field)
        try:
            check(original)
        except (TypeError, ValueError):
            original = []
        sections[field] = original
    if not sections["analyzed_comparisons"] and any(r.topic == "observed_comparison" for r in requirements):
        for identifier in ledger.comparisons:
            try:
                _comparisons([identifier], ledger)
            except ValueError:
                continue
            sections["analyzed_comparisons"].append(identifier)
    omitted = set()
    rows = []
    for index, requirement in enumerate(requirements, 1):
        answer = recovered.get(index)
        if answer is not None and not (
            requirement.topic == "observed_comparison" and answer["status"] == Resolution.ANSWERED
            and not sections["analyzed_comparisons"]
        ):
            rows.append(answer)
            continue
        status = Resolution.STAGE5 if requirement.topic in _STAGE5 else Resolution.UNSUPPORTED
        rows.append({"requirement": index, "status": status, "source_ids": [], "fact_paths": [],
                     "summary": "The submitted claim could not be verified from the retrieved evidence."})
        if not ledger.host_answers(requirement.topic):
            omitted.add(index)
    repaired, errors = validate_draft({**sections, "answers": rows}, requirements, ledger, context)
    if errors:
        return None, ()
    return repaired, tuple(sorted(omitted))


def _describe_view(view) -> str:
    if view is None:
        return "unavailable"
    if view.value is None:
        return f"{view.name} {view.status}"
    return f"{view.name} {view.value} {view.unit} ({view.status})"


def _arm_finding(arm: ArmSummary) -> str:
    deliveries = ", ".join(row.delivery_id for row in arm.assignments)
    secondary = arm.secondary
    limit = ("limit unestablished" if secondary is None or secondary.meets_limit is None else
             "meets the limit" if secondary.meets_limit else "misses the limit")
    basis = []
    if arm.primitives.get("qualifying_outcomes") is not None:
        basis.append(f"{arm.primitives['qualifying_outcomes']} qualifying outcomes")
    if arm.primitives.get("outcome_spend_usd") is not None:
        basis.append(f"USD {arm.primitives['outcome_spend_usd']} covered spend")
    if arm.primitives.get("secondary_numerator") is not None and arm.primitives.get("secondary_denominator") is not None:
        basis.append(f"{arm.primitives['secondary_numerator']}/{arm.primitives['secondary_denominator']} secondary events")
    detail = f" [{', '.join(basis)}]" if basis else ""
    return (f"{arm.arm_id} ({deliveries}) had {_describe_view(arm.primary)} and "
            f"{_describe_view(secondary.metric if secondary else None)}, {limit}{detail}.")


def _comparison_fields(comparison: ComparisonSummary):
    assignments = [assignment for arm in comparison.arms for assignment in arm.assignments]
    findings = [_arm_finding(arm) for arm in comparison.arms]
    if comparison.issues or any(arm.issues for arm in comparison.arms) or not comparison.exposure_basis:
        findings.append("Use the arm results descriptively. Assignment or measurement limits restrict attribution.")
    return {
        "status": "analyzed", "comparison_id": comparison.comparison_id,
        "arms": [arm.arm_id for arm in comparison.arms],
        "varied": sorted({row.changed_element for row in assignments if row.changed_element}),
        "held_fixed": sorted({row.held_fixed for row in assignments if row.held_fixed}),
        "finding": " ".join(findings),
    }


def materialize(draft: Draft, ledger: Ledger, context: CaseContext) -> Decision:
    cited = {identifier for answer in draft.answers for identifier in answer.source_ids}
    summaries = list(ledger.stage5_summaries)
    for answer in draft.answers:
        if ledger.rollout is not None and ledger.host_answers(ledger.interpreted_topics[answer.requirement - 1]):
            continue
        summary = answer.summary
        if answer.fact_paths:
            facts = [ledger.fact(path, answer.source_ids).render() for path in answer.fact_paths]
            summary += f" ({', '.join(facts)})."
        if answer.status is not Resolution.ANSWERED:
            summary += f" [{answer.status.value}]"
        summaries.append(summary)
    metrics = []
    rollout = ledger.rollout
    allocations = rollout.result.allocations if rollout is not None and rollout.verified else ()
    for placement in sorted(set(draft.metrics) | {row.placement for row in allocations}):
        guard = ledger.guards.get(placement)
        projected = rollout.metric_row(placement, guard) if rollout is not None else None
        if projected is not None:
            metrics.append(projected)
        elif guard is not None:
            metrics.append({**placement.published_fields(), "primary": guard.primary.fields(),
                            "secondary": guard.secondary.fields()})
        cited.update(ledger.row_sources.get(placement, ()))
    for placement, reason in draft.exclusions:
        if rollout is not None:
            continue
        summaries.append(f"{placement.ad_id} in {placement.scope_id} was excluded for {reason.replace('_', ' ')}.")
        cited.update((placement.ad_id, placement.scope_id))
        if placement in ledger.row_sources:
            cited.update(ledger.row_sources[placement])
        if placement in ledger.constraints:
            cited.update(ledger.constraints[placement].source_ids)
    for comparison_id in draft.comparisons:
        cited.add(comparison_id)
        for arm in ledger.comparisons[comparison_id].arms:
            cited.update(row.delivery_id for row in arm.assignments)
            for view in (arm.primary, arm.secondary.metric if arm.secondary else None):
                if view and view.coverage:
                    cited.update(view.coverage.selected_report_ids)
    analyzed = tuple(
        {**_comparison_fields(ledger.comparisons[key]), "finding": ledger.stage5_findings[key]}
        if key in ledger.stage5_findings else _comparison_fields(ledger.comparisons[key])
        for key in draft.comparisons
    )
    cited.update(item["ad_variant_id"] for item in draft.copy_recommendations)
    market_order = ledger.net_media_market_order(context)
    if market_order:
        ranked = []
        for entry in market_order:
            cited.update(entry["source_ids"])
            ranked.append(f"{entry['market'] or entry['scope_id']} {entry['ad_id']} "
                          f"at ${entry['net_per_media_dollar']} net per media dollar")
        summaries.append("Historical order across eligible markets by net contribution per media dollar is "
                         + ", then ".join(ranked) + ".")
    budget = remaining_budget(context.budget_usd, tuple(row.amount_usd for row in allocations))
    if rollout is None:
        summaries.append("Stage 3 leaves the remaining rollout budget unallocated pending budget optimization.")
    else:
        cited.update(ref.source_id for ref in rollout.sources())
        summaries.append(rollout.rationale())
    cited.update(ref.source_id for ref in ledger.stage5_sources)
    refs = tuple(ledger.sources[key].evidence_entry() for key in sorted(cited & ledger.sources.keys()))
    return Decision(context.request.case_id, allocations, budget, tuple(metrics),
                    draft.copy_recommendations + tuple(ledger.stage5_creative),
                    analyzed + tuple(ledger.stage5_comparisons),
                    refs, " ".join(summaries))


def validate_decision(decision: Decision, ledger: Ledger, context: CaseContext) -> None:
    """Check published Stage 3 fields before returning an output-shaped decision."""
    rollout = ledger.rollout
    allocations = rollout.result.allocations if rollout is not None and rollout.verified else ()
    expected_budget = rollout.result.unallocated_usd if rollout is not None and rollout.verified else context.budget_usd
    if (decision.case_id != context.request.case_id or decision.allocations != allocations
            or not isinstance(decision.unallocated_budget_usd, Decimal)
            or not decision.unallocated_budget_usd.is_finite()
            or decision.unallocated_budget_usd != expected_budget or not decision.rationale.strip()
            or (rollout is not None and not decision.rationale.endswith(rollout.rationale()))):
        raise ValueError("Invalid budget, identity or rollout rationale")
    statuses = {"confirmed", "pending", "unavailable", "partial_window", "projected"}
    placements = set()
    for row in decision.decision_metrics:
        _object(row, ("ad_variant_id", "scope", "primary", "secondary"))
        _object(row["scope"], ("scope_id",))
        place = Placement(row["scope"]["scope_id"], row["ad_variant_id"])
        if place in placements:
            raise ValueError("Duplicate published metric placement")
        placements.add(place)
        expected = ledger.guards.get(place)
        projection = rollout.metric_row(place, expected) if rollout is not None else None
        if projection is not None:
            if row != projection:
                raise ValueError("Published projection contradicts the verified rollout")
            continue
        if expected is None:
            raise ValueError("Invalid Stage 3 metric placement")
        for key, fields in (("primary", expected.primary.fields()), ("secondary", expected.secondary.fields())):
            projected = row[key]
            _object(projected, fields)
            value, status = projected["value"], projected["status"]
            if (status not in statuses
                    or (status in ("confirmed", "projected") and value is None)
                    or (status in ("pending", "unavailable") and value is not None)
                    or (value is not None and (type(value) not in (int, Decimal)
                                               or isinstance(value, Decimal) and not value.is_finite()))
                    or projected != fields):
                raise ValueError("Stage 3 metric contradicts source fields or settlement")
        secondary = row["secondary"]
        if (secondary["operator"] != context.request.secondary_operator
                or secondary["limit"] != context.request.secondary_limit_pct
                or secondary["name"] != context.request.secondary_metric
                or secondary["meets_limit"] is not expected.secondary.meets_limit
                or row["primary"]["name"] != context.request.objective):
            raise ValueError("Stage 3 result contradicts the case metric or limit")
    cited = set()
    for entry in decision.evidence_refs:
        _object(entry, ("source_id", "detail"))
        source = ledger.sources.get(entry["source_id"])
        if (source is None or entry["source_id"] in cited or source.evidence_entry() != entry
                or (source.published_on and source.published_on > context.request.as_of)):
            raise ValueError("Invalid published evidence reference")
        cited.add(entry["source_id"])
    if rollout is not None and (
        not {item.placement for item in allocations} <= placements
        or not {ref.source_id for ref in rollout.sources()} <= cited
    ):
        raise ValueError("Published rollout is missing metrics or evidence")
    for comparison in decision.comparisons:
        if comparison in ledger.stage5_comparisons:
            if comparison.get("available_for_test_usd", expected_budget) != expected_budget:
                raise ValueError("Proposed experiment must use the verified rollout residual")
            continue
        _object(comparison, ("status", "comparison_id", "arms", "varied", "held_fixed", "finding"))
        record = ledger.comparisons.get(comparison["comparison_id"])
        expected = _comparison_fields(record) if record else None
        if expected and comparison["comparison_id"] in ledger.stage5_findings:
            expected["finding"] = ledger.stage5_findings[comparison["comparison_id"]]
        if record is None or comparison["comparison_id"] not in cited or comparison != expected:
            raise ValueError("Invalid published comparison")
    for recommendation in decision.creative_recommendations:
        if recommendation in ledger.stage5_creative:
            if recommendation["ad_variant_id"] not in cited:
                raise ValueError("Observed creative recommendation is missing its citation")
            continue
        _object(recommendation, ("ad_variant_id", "element", "reference", "proposed_change"))
        variant = recommendation["ad_variant_id"]
        record = ledger.creatives.get(variant)
        element = recommendation["element"]
        if (record is None or variant not in cited or element not in ("copy", "headline", "cta")
                or recommendation["reference"] not in (getattr(record, element) or "")):
            raise ValueError("Invalid published creative reference")
