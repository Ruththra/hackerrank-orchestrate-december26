"""Strict structural checks for the official plan CSV."""

import csv
from decimal import Decimal

from agent.provider import parse_json
from agent.synthesis import CSV_HEADER

STATUS = {"confirmed", "pending", "unavailable", "partial_window", "projected"}


def number(value):
    if type(value) not in (int, Decimal):
        return False
    finite = Decimal(value)
    if not finite.is_finite():
        return False
    parts = finite.as_tuple()
    return -100 <= parts.exponent <= 100 and len(parts.digits) <= 100


def money(value):
    return number(value) and Decimal(value) >= 0 and (
        (exact := Decimal(value).as_integer_ratio())[0] * 100 % exact[1] == 0)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def string_list(value):
    return type(value) is list and bool(value) and all(map(text, value))


def parse_row(row):
    if tuple(row) != CSV_HEADER or any(value is None for value in row.values()):
        raise ValueError("CSV row differs from the release header")
    result = {}
    for key, value in row.items():
        if not isinstance(value, str):
            raise ValueError(f"invalid text field {key}")
        if key.endswith("_json"):
            if len(value.encode()) > 256_000:
                raise ValueError(f"oversized {key}")
            items = parse_json(value)
            if type(items) is not list or any(type(item) is not dict for item in items):
                raise ValueError(f"{key} requires an array of objects")
            result[key] = items
        elif key == "unallocated_budget_usd":
            result[key] = Decimal(value)
            if not money(result[key]):
                raise ValueError("invalid residual amount")
        elif not text(value):
            raise ValueError(f"missing {key}")
        else:
            result[key] = value
    return result


def read_rows(path, expected):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != CSV_HEADER:
            raise ValueError("incorrect CSV header")
        rows = {}
        for row in reader:
            identifier = row["case_id"]
            if identifier not in expected or identifier in rows:
                raise ValueError("unknown or duplicate plan case")
            rows[identifier] = row
    return rows


def placement(item):
    scope = item.get("scope")
    if type(scope) is dict and text(scope.get("scope_id")) and text(item.get("ad_variant_id")):
        return scope["scope_id"], item["ad_variant_id"]
    return None
