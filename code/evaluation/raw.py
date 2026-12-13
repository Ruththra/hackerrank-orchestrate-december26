"""Independent, read-only release lookups for the evaluator."""

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from functools import cached_property
import re
import sqlite3

from agent.evidence import Database


@contextmanager
def open_raw(dataset):
    def uri(db):
        return dataset.database_file(db).path.as_uri() + "?mode=ro"

    with closing(sqlite3.connect(uri(Database.ADS), uri=True)) as db:
        db.row_factory = sqlite3.Row
        for database in Database:
            if database is not Database.ADS:
                db.execute(f"ATTACH DATABASE ? AS {database.alias}", (uri(database),))
        yield db


class RawCase:
    def __init__(self, db, dataset, context):
        self.db, self.dataset, self.context = db, dataset, context
        self.req = context.request
        self.params = {"case": self.req.case_id, "campaign": self.req.campaign_id,
                       "cutoff": self.req.as_of.isoformat()}

    @cached_property
    def deliveries(self):
        return {row["delivery_id"]: row for row in self.db.execute("""
            SELECT d.*, a.ad_copy, a.cta, a.media_path, a.ad_source, s.eligible, s.max_spend_usd,
                   s.region, s.country, s.language, s.audience, s.platform, s.channel
            FROM delivery_report.delivery_report d
            JOIN main.ads a ON a.ad_id=d.ad_id
            JOIN case_scopes.case_scopes s ON s.scope_id=d.scope_id
            WHERE d.delivery_date<=:cutoff AND a.campaign_id=:campaign AND
                ((a.ad_source='campaign' AND s.case_id=:case) OR (a.ad_source='peer' AND s.case_id IS NULL))
            ORDER BY d.delivery_id
        """, self.params)}

    @cached_property
    def scopes(self):
        return {r["scope_id"]: r for r in self.db.execute(
            "SELECT * FROM case_scopes.case_scopes WHERE case_id=:case", self.params)}

    @cached_property
    def placements(self):
        groups = defaultdict(list)
        for row in self.deliveries.values():
            if row["ad_source"] == "campaign":
                groups[row["scope_id"], row["ad_id"]].append(row)
        return groups

    @cached_property
    def limits(self):
        return list(self.db.execute("""
            SELECT l.* FROM ad_limits.ad_limits l JOIN case_scopes.case_scopes s USING(scope_id)
            JOIN main.ads a USING(ad_id) WHERE s.case_id=:case AND a.campaign_id=:campaign
            AND a.ad_source='campaign' AND l.reported_on<=:cutoff
            ORDER BY l.effective_on DESC,l.reported_on DESC,l.limit_id
        """, self.params))

    def reports(self, family, delivery):
        alias = family.value
        identifier = "segment_report_id" if family is Database.VIDEO_SEGMENT_METRICS else "report_id"
        return self.db.execute(f"""
            SELECT * FROM {alias}.{alias} WHERE delivery_id=:delivery AND reported_on<=:cutoff
            ORDER BY reported_on DESC,{identifier}
        """, {**self.params, "delivery": delivery})

    @cached_property
    def comparisons(self):
        owned = {d for d, row in self.deliveries.items() if row["ad_source"] == "campaign"}
        if not owned:
            return {}
        slots = ",".join("?" for _ in owned)
        rows = self.db.execute(f"""
            SELECT * FROM ab_tests.ab_tests WHERE reported_on<=? AND comparison_id IN (
                SELECT comparison_id FROM ab_tests.ab_tests WHERE reported_on<=? AND delivery_id IN ({slots})
            ) ORDER BY comparison_id,arm_id,delivery_id
        """, (self.params["cutoff"], self.params["cutoff"], *sorted(owned)))
        groups = defaultdict(list)
        for row in rows:
            groups[row["comparison_id"]].append(row)
        return {k: rs for k, rs in groups.items() if all(r["delivery_id"] in owned for r in rs)}

    @cached_property
    def sources(self):
        visible = {self.req.case_id, self.context.requirements.source.relative_path, *self.scopes, *self.deliveries}
        origin = self.req.origin
        request_ref = f"{origin.source.relative_path}:{origin.first_line}"
        visible.update((request_ref, *(f"{request_ref}:{field}" for field in self.req.raw_values)))
        for name, field in self.context.requirements.fields.items():
            prefix = f"{self.context.requirements.source.relative_path}:{field.line}"
            visible.update((prefix, f"{prefix}:{name}"))
        for row in self.deliveries.values():
            visible.update((row["ad_id"], row["scope_id"]))
            visible.update(row["media_path"].splitlines())
            for family in (Database.OUTCOME_REPORTS, Database.SECONDARY_REPORTS, Database.VIDEO_SEGMENT_METRICS):
                column = "segment_report_id" if family is Database.VIDEO_SEGMENT_METRICS else "report_id"
                visible.update(r[column] for r in self.reports(family, row["delivery_id"]))
        visible.update(r["limit_id"] for r in self.limits)
        visible.update(self.comparisons)
        return visible

    @cached_property
    def media_cues(self):
        cues = defaultdict(list)
        for row in self.deliveries.values():
            cues[row["ad_id"]].extend((row["ad_copy"], row["cta"], *row["media_path"].splitlines()))
        return cues

    def limit(self, key, as_on):
        rows = [row for row in self.limits if (row["scope_id"], row["ad_id"]) == key
                and row["effective_on"] <= as_on.isoformat()]
        if not rows:
            return None, False
        best = rows[0]
        conflicts = any((row["effective_on"], row["reported_on"]) == (best["effective_on"], best["reported_on"])
                        and tuple(row)[3:] != tuple(best)[3:] for row in rows[1:])
        return best, conflicts

    def primitives(self, deliveries):
        """Compute visible settled primitives, withholding ambiguous or incompatible totals."""
        outcome, secondary = [], []
        for delivery in deliveries:
            identifier = delivery["delivery_id"]
            counts = [r for r in self.reports(Database.OUTCOME_REPORTS, identifier)
                      if (r["event"], r["stage"]) == (self.req.success_event, "outcome")]
            rates = [r for r in self.reports(Database.SECONDARY_REPORTS, identifier)
                     if r["metric"] == self.req.secondary_metric]
            outcome.append(self._settled(counts, delivery, "count"))
            secondary.append(self._settled(rates, delivery, "numerator"))
        compatible = len({r["measurement_definition"] for r in outcome if r}) <= 1
        count = sum(r["count"] for r in outcome) if outcome and all(outcome) and compatible else None
        spend = sum((Decimal(str(r["spend_usd"])) for r in deliveries), Decimal(0)) if count is not None else None
        rate = None
        if secondary and all(secondary) and len({r["window_days"] for r in secondary}) == 1:
            num = sum(r["numerator"] for r in secondary)
            den = sum(r["denominator"] for r in secondary)
            if den > 0:
                rate = Fraction(100 * num, den)
        refs = tuple(r["report_id"] for r in (*outcome, *secondary) if r)
        return count, spend, rate, refs

    @staticmethod
    def _settled(records, delivery, measurement):
        if not records or (len(records) > 1 and records[0]["reported_on"] == records[1]["reported_on"]):
            return None
        latest = records[0]
        if latest[measurement] is None or latest["settles_on"] is not None:
            return None
        if measurement == "numerator":
            end = date.fromisoformat(delivery["delivery_date"]) + timedelta(days=latest["window_days"])
            if not latest["denominator"] or latest["reported_on"] < end.isoformat():
                return None
        else:
            text = latest["measurement_definition"] or ""
            if re.search(r"^provisional |reconciliation pending|dashboard (?:export|placeholder)|"
                         r"review still open|partial export|final day is incomplete|first six hours", text, re.I):
                return None
            window = re.search(r"Reporting window \d{4}-\d\d-\d\d through (\d{4}-\d\d-\d\d)", text)
            if window and latest["reported_on"] < window[1]:
                return None
        return latest

    def creative_segment_matches(self, deliveries, source_id, reference):
        times = re.findall(r"(\d{1,2}):(\d{2}(?:\.\d+)?)", reference)
        if len(times) != 2:
            return False
        bounds = tuple(60_000 * int(minutes) + 1000 * Decimal(seconds) for minutes, seconds in times)
        return any(
            r["segment_report_id"] == source_id and bounds == (r["segment_start_ms"], r["segment_end_ms"])
            for delivery in deliveries for r in self.reports(Database.VIDEO_SEGMENT_METRICS, delivery)
        )

    def served_bounds(self, delivery, start, end):
        newest = {}
        tied = set()
        for report in self.reports(Database.VIDEO_SEGMENT_METRICS, delivery):
            window = (report["segment_start_ms"], report["segment_end_ms"])
            if window not in newest:
                newest[window] = report["reported_on"]
            elif newest[window] == report["reported_on"]:
                tied.add(window)
        windows = sorted(newest)
        return (windows and not tied and start == windows[0][0] and 0 <= windows[-1][1] - end <= 25
                and all(left[1] == right[0] for left, right in zip(windows, windows[1:])))
