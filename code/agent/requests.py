"""Typed request and brief ingestion for one run and one input mode."""

from collections.abc import Iterator, Mapping
import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
import re
from types import MappingProxyType

from .evidence import Dataset, EvidenceError, EvidenceErrorCode, SourceFile


class InputMode(StrEnum):
    SCORED = "scored"
    SAMPLE = "sample"


class Objective(StrEnum):
    COST_PER_OUTCOME = "cost_per_outcome"
    MAX_CONFIRMED_OUTCOMES = "max_confirmed_outcomes"
    NET_VALUE = "net_value"


class SecondaryOperator(StrEnum):
    AT_MOST = "<="
    AT_LEAST = ">="


@dataclass(frozen=True)
class RequestOrigin:
    source: SourceFile
    mode: InputMode
    first_line: int
    last_line: int


@dataclass(frozen=True)
class MarketingRequest:
    case_id: str
    campaign_id: str
    question: str
    as_of: date
    decision_deadline: date
    budget_usd: Decimal
    objective: Objective
    success_event: str
    outcome_value_usd: Decimal | None
    incentive_cost_usd: Decimal | None
    secondary_metric: str
    secondary_operator: SecondaryOperator
    secondary_limit_pct: Decimal
    origin: RequestOrigin
    raw_values: Mapping[str, str]


@dataclass(frozen=True)
class BriefField:
    value: str
    line: int


@dataclass(frozen=True)
class CampaignRequirements:
    campaign_id: str
    client: str
    title: str
    primary_metric: str
    qualifying_outcome: str
    total_budget_usd: Decimal
    testing_allowance_usd: Decimal
    decision_deadline_text: str
    source: SourceFile
    raw_text: str
    fields: Mapping[str, BriefField]


@dataclass(frozen=True)
class CaseContext:
    request: MarketingRequest
    requirements: CampaignRequirements

    @property
    def budget_usd(self) -> Decimal:
        """The case's remaining budget governs the decision."""
        return self.request.budget_usd

    @property
    def budget_conflict(self) -> bool:
        """Flag a reported case balance above the brief's total for later review."""
        return self.budget_usd > self.requirements.total_budget_usd


@dataclass(frozen=True)
class CaseRegistry:
    mode: InputMode
    campaigns: Mapping[str, CampaignRequirements]
    _cases: Mapping[str, CaseContext]

    def __iter__(self) -> Iterator[CaseContext]:
        return iter(self._cases.values())

    def __len__(self) -> int:
        return len(self._cases)

    def case(self, case_id: str) -> CaseContext:
        context = self._cases.get(case_id)
        if context is None:
            raise EvidenceError(
                EvidenceErrorCode.UNKNOWN_CASE, f"No case {case_id!r} in the {self.mode} input"
            )
        return context

    def campaign(self, campaign_id: str) -> CampaignRequirements:
        requirements = self.campaigns.get(campaign_id)
        if requirements is None:
            raise EvidenceError(
                EvidenceErrorCode.UNKNOWN_CAMPAIGN, f"No brief for campaign {campaign_id!r}"
            )
        return requirements


_REQUEST_HEADER = (
    "case_id", "campaign_id", "question", "as_of", "decision_deadline", "budget_usd",
    "objective", "success_event", "outcome_value_usd", "incentive_cost_usd",
    "secondary_metric", "secondary_operator", "secondary_limit_pct",
)
_OPTIONAL_REQUEST_FIELDS = {"outcome_value_usd", "incentive_cost_usd"}
_BRIEF_FIELDS = (
    "Campaign ID", "Primary metric", "Qualifying outcome", "Total budget",
    "Testing allowance", "Decision deadline",
)
_BRIEF_FIELD = re.compile(r"^- \*\*([^*]+)\*\*[ \t]*(.*)$")
_IDENTIFIER = re.compile(r"[^\s`]+")
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _identifier(value: str, field: str) -> str:
    if _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{field} must contain one identifier")
    return value


def _amount(value: str, field: str) -> Decimal:
    value = value.strip()
    if _DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{field} must be a finite decimal number")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"{field} must be a finite decimal number") from error
    if not number.is_finite() or number < 0:
        raise ValueError(f"{field} must be finite and nonnegative")
    return number


def _optional_amount(values: Mapping[str, str], field: str) -> Decimal | None:
    value = values[field]
    return _amount(value, field) if value.strip() else None


def _calendar_day(value: str, field: str) -> date:
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{field} must be a valid YYYY-MM-DD date") from error
    raise ValueError(f"{field} must be a valid YYYY-MM-DD date")


def _parse_request(values: dict[str, str], origin: RequestOrigin) -> MarketingRequest:
    for field, value in values.items():
        if field not in _OPTIONAL_REQUEST_FIELDS and not value.strip():
            raise ValueError(f"missing required value for {field}")
    cutoff = _calendar_day(values["as_of"], "as_of")
    deadline = _calendar_day(values["decision_deadline"], "decision_deadline")
    if deadline < cutoff:
        raise ValueError("decision_deadline precedes as_of")
    limit = _amount(values["secondary_limit_pct"], "secondary_limit_pct")
    if limit > 100:
        raise ValueError("secondary_limit_pct must be between 0 and 100")
    try:
        objective = Objective(values["objective"])
    except ValueError as error:
        raise ValueError(f"unsupported objective {values['objective']!r}") from error
    try:
        operator = SecondaryOperator(values["secondary_operator"])
    except ValueError as error:
        raise ValueError(f"unsupported secondary_operator {values['secondary_operator']!r}") from error
    return MarketingRequest(
        case_id=_identifier(values["case_id"], "case_id"),
        campaign_id=_identifier(values["campaign_id"], "campaign_id"),
        question=values["question"],
        as_of=cutoff,
        decision_deadline=deadline,
        budget_usd=_amount(values["budget_usd"], "budget_usd"),
        objective=objective,
        success_event=values["success_event"],
        outcome_value_usd=_optional_amount(values, "outcome_value_usd"),
        incentive_cost_usd=_optional_amount(values, "incentive_cost_usd"),
        secondary_metric=values["secondary_metric"],
        secondary_operator=operator,
        secondary_limit_pct=limit,
        origin=origin,
        raw_values=MappingProxyType(values),
    )


def _load_requests(source: SourceFile, mode: InputMode) -> dict[str, MarketingRequest]:
    requests: dict[str, MarketingRequest] = {}
    line = 1
    try:
        with source.path.open(encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            header = tuple(next(reader, ()))
            if header != _REQUEST_HEADER:
                missing = [field for field in _REQUEST_HEADER if field not in header]
                detail = f"missing columns {', '.join(missing)}" if missing else "unexpected column names or order"
                raise ValueError(f"invalid request header ({detail})")
            while True:
                line = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                if len(row) != len(header):
                    raise ValueError(f"expected {len(header)} columns, found {len(row)}")
                request = _parse_request(
                    dict(zip(header, row, strict=True)),
                    RequestOrigin(source, mode, line, reader.line_num),
                )
                if request.case_id in requests:
                    first = requests[request.case_id].origin.first_line
                    raise EvidenceError(
                        EvidenceErrorCode.DUPLICATE_CASE,
                        f"line {line}: duplicate case {request.case_id!r} (first seen at line {first})",
                        source=source.relative_path,
                    )
                requests[request.case_id] = request
            if not requests:
                raise ValueError("expected at least one request")
    except UnicodeDecodeError as error:
        raise EvidenceError(
            EvidenceErrorCode.INVALID_REQUEST, "Request CSV must be valid UTF-8",
            source=source.relative_path,
        ) from error
    except (csv.Error, ValueError) as error:
        raise EvidenceError(
            EvidenceErrorCode.INVALID_REQUEST, f"line {line}: {error}", source=source.relative_path
        ) from error
    except OSError as error:
        raise EvidenceError(
            EvidenceErrorCode.INACCESSIBLE_SOURCE, "Request CSV could not be read",
            source=source.relative_path,
        ) from error
    return requests


def _brief_budget(field: BriefField, label: str, pattern: str) -> Decimal:
    match = re.fullmatch(pattern, field.value)
    if match is None:
        raise ValueError(f"line {field.line}: unsupported {label} format")
    return _amount(match[1], f"line {field.line}: {label}")


def _parse_brief(text: str, source: SourceFile) -> CampaignRequirements:
    lines = text.splitlines()
    first = lines[0] if lines else ""
    heading = first.removeprefix("# ").strip()
    client, separator, title = heading.partition(" · ")
    if not (first.startswith("# ") and separator and client.strip() and title.strip()):
        raise ValueError("line 1: expected a client and campaign title in the brief heading")
    fields: dict[str, BriefField] = {}
    for number, line in enumerate(lines, start=1):
        match = _BRIEF_FIELD.fullmatch(line)
        if match is None:
            continue
        label, value = match[1], match[2]
        if label in fields:
            raise ValueError(
                f"line {number}: ambiguous {label!r} (also on line {fields[label].line})"
            )
        fields[label] = BriefField(value, number)
    for label in _BRIEF_FIELDS:
        if label not in fields:
            raise ValueError(f"missing required brief field {label!r}")
        if not fields[label].value.strip():
            raise ValueError(f"line {fields[label].line}: missing value for {label!r}")
    identity = fields["Campaign ID"]
    campaign_id = identity.value.strip()
    if campaign_id.startswith("`") and campaign_id.endswith("`"):
        campaign_id = campaign_id[1:-1]
    campaign_id = _identifier(campaign_id, f"line {identity.line}: Campaign ID")
    return CampaignRequirements(
        campaign_id=campaign_id,
        client=client,
        title=title,
        primary_metric=fields["Primary metric"].value,
        qualifying_outcome=fields["Qualifying outcome"].value,
        total_budget_usd=_brief_budget(fields["Total budget"], "Total budget", r"USD (.+)\."),
        testing_allowance_usd=_brief_budget(
            fields["Testing allowance"], "Testing allowance", r"Up to USD (.+) of the total\."
        ),
        decision_deadline_text=fields["Decision deadline"].value,
        source=source,
        raw_text=text,
        fields=MappingProxyType(fields),
    )


def _load_campaigns(dataset: Dataset) -> dict[str, CampaignRequirements]:
    campaigns: dict[str, CampaignRequirements] = {}
    for source in dataset.brief_files():
        try:
            with source.path.open(encoding="utf-8", newline="") as handle:
                requirements = _parse_brief(handle.read(), source)
        except ValueError as error:
            raise EvidenceError(
                EvidenceErrorCode.INVALID_BRIEF, str(error), source=source.relative_path
            ) from error
        except OSError as error:
            raise EvidenceError(
                EvidenceErrorCode.INACCESSIBLE_SOURCE, "Campaign brief could not be read",
                source=source.relative_path,
            ) from error
        previous = campaigns.get(requirements.campaign_id)
        if previous is not None:
            raise EvidenceError(
                EvidenceErrorCode.DUPLICATE_CAMPAIGN,
                f"duplicate campaign ID {requirements.campaign_id!r} also in {previous.source.relative_path}",
                source=source.relative_path,
            )
        campaigns[requirements.campaign_id] = requirements
    return campaigns


def load_cases(dataset: Dataset, *, mode: InputMode = InputMode.SCORED) -> CaseRegistry:
    """Load exactly one CSV and bind its ordered requests to the shared brief registry."""
    if not isinstance(mode, InputMode):
        raise EvidenceError(EvidenceErrorCode.CONFIGURATION, "Expected a supported InputMode")
    requests = _load_requests(dataset.request_csv(sample=mode is InputMode.SAMPLE), mode)
    campaigns = _load_campaigns(dataset)
    cases = {}
    for case_id, request in requests.items():
        requirements = campaigns.get(request.campaign_id)
        if requirements is None:
            raise EvidenceError(
                EvidenceErrorCode.UNKNOWN_CAMPAIGN,
                f"line {request.origin.first_line}: case {case_id!r} refers to unknown campaign "
                f"{request.campaign_id!r}",
                source=request.origin.source.relative_path,
            )
        cases[case_id] = CaseContext(request, requirements)
    return CaseRegistry(mode, MappingProxyType(campaigns), MappingProxyType(cases))
