"""Qualified release references and deterministic, exact JSON."""

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from hashlib import sha256
from json.encoder import encode_basestring_ascii

from .relational import DeliveryPrimitives
from .requests import CaseContext


@dataclass(frozen=True)
class SourceRef:
    source: str
    key: tuple[str, ...]
    detail: str
    published_on: date | None = None
    field: str | None = None
    sha256: str | None = None

    @property
    def source_id(self) -> str:
        if self.source.endswith(".csv") or self.source.endswith(".md"):
            return f"{self.source}:{self.key[-1]}" + (f":{self.field}" if self.field else "")
        return self.key[0]

    def evidence_entry(self) -> dict[str, str]:
        """The competition's compact evidence_refs_json citation shape."""
        return {"source_id": self.source_id, "detail": self.detail}


def request_ref(context: CaseContext, field: str) -> SourceRef:
    origin = context.request.origin
    return SourceRef(origin.source.relative_path, (context.request.case_id, str(origin.first_line)),
                     "Case request field", field=field)


def brief_ref(context: CaseContext, label: str) -> SourceRef:
    requirement = context.requirements
    return SourceRef(requirement.source.relative_path,
                     (requirement.campaign_id, str(requirement.fields[label].line)),
                     "Campaign brief field", field=label)


def delivery_refs(delivery: DeliveryPrimitives) -> tuple[SourceRef, ...]:
    return (
        SourceRef("case_scopes", (delivery.scope_id,), "Delivery scope"),
        SourceRef("ads", (delivery.ad_id,), "Served advertisement"),
        SourceRef("delivery_report", (delivery.delivery_id,), "Delivery primitives", delivery.delivery_date),
    )


def exact_json(value: object) -> str:
    """Encode only finite, typed JSON values using an exact Decimal number token."""
    if isinstance(value, str):
        return encode_basestring_ascii(value)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Tool JSON requires finite numbers")
        # Decimal emits a valid JSON exponent and retains all input digits.
        return str(value)
    if isinstance(value, Enum):
        return exact_json(value.value)
    if isinstance(value, date):
        return exact_json(value.isoformat())
    if isinstance(value, Fraction):
        return exact_json({"numerator": value.numerator, "denominator": value.denominator})
    if is_dataclass(value) and not isinstance(value, type):
        return exact_json({field.name: getattr(value, field.name) for field in fields(value)})
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Tool JSON requires string object keys")
        return "{" + ",".join(f"{encode_basestring_ascii(key)}:{exact_json(value[key])}"
                              for key in sorted(value)) + "}"
    if isinstance(value, (tuple, list)):
        return "[" + ",".join(exact_json(item) for item in value) + "]"
    raise TypeError(f"Unsupported tool JSON type: {type(value).__name__}")


def result_digest(value: object) -> str:
    return sha256(exact_json(value).encode("ascii")).hexdigest()
