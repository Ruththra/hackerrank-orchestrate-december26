"""Run from the repository root with PYTHONPATH=code python3 tests/benchmark_stage2.py."""

from collections import Counter, defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import resource
import sqlite3
from statistics import median
from time import perf_counter_ns

from agent.comparisons import ComparisonReader
from agent.constraints import ConstraintReader
from agent.decision import calculate_case
from agent.evidence import Dataset, open_evidence
from agent.media import MediaReader
from agent.relational import RelationalEvidenceReader
from agent.requests import InputMode, load_cases
from agent.temporal import TemporalPolicy, select_owned, select_peers
from agent.tools import EvidenceTools, ToolName


RELEASE = Path(__file__).resolve().parents[1] / "dataset"


class Measurements:
    def __init__(self):
        self.times = Counter()
        self.queries = Counter()
        self.sql = 0

    def instrument(self, reader):
        self.query = reader.query
        reader.query = self.count_query

    def count_query(self, sql, parameters=()):
        self.sql += 1
        return self.query(sql, parameters)

    @contextmanager
    def stage(self, label):
        start, sql = perf_counter_ns(), self.sql
        yield
        self.times[label] += perf_counter_ns() - start
        self.queries[label] += self.sql - sql

    def results(self):
        return {label: {"ms": round(duration / 1e6, 3), "sql": self.queries[label]}
                for label, duration in sorted(self.times.items())}


def distribution(values, divisor=1):
    ordered = sorted(values)
    return {
        "median": round(median(ordered) / divisor, 3),
        "p95": round(ordered[(len(ordered) * 95 + 99) // 100 - 1] / divisor, 3),
        "max": round(ordered[-1] / divisor, 3),
    }


def direct_phases(dataset, registry, reader, meters):
    relational = RelationalEvidenceReader(reader, registry)
    constraints = ConstraintReader(reader, registry)
    comparisons = ComparisonReader(reader, registry)
    media = MediaReader(dataset, reader, registry)
    for case in registry:
        policy = TemporalPolicy(case)
        with meters.stage("evidence"):
            owned, peers = relational.owned(case), relational.peers(case)
        with meters.stage("snapshot"):
            selected = select_owned(policy, owned)
            select_peers(policy, peers)
        with meters.stage("metrics"):
            metrics = calculate_case(selected)
        with meters.stage("constraints"):
            packet = constraints.retrieve(selected, metrics)
        with meters.stage("comparisons"):
            comparisons.retrieve(selected)
        with meters.stage("media"):
            if selected.ads:
                ad = min(selected.ads, key=lambda a: a.ad_id)
                media.creative(selected, ad.ad_id, constraints=packet)
            media.segments(selected)


def tool_phases(dataset, registry, reader, meters, samples, focused_sizes, wire_digest):
    run = EvidenceTools(dataset, reader, registry)
    for case in registry:
        session = run.bind(case)
        calls = []
        first = {}
        for tool in ToolName:
            args = None
            if tool is ToolName.CREATIVE:
                ad_id = min(row.ad.ad_id for row in first[ToolName.OWNED].data.items)
                args = {"ad_id": ad_id}
            while True:
                with meters.stage("tool_first"):
                    response = session.call(tool, args)
                if response.error:
                    raise RuntimeError(response.error)
                trace = session.traces[-1]
                calls.append((tool, args, trace.result_sha256))
                first.setdefault(tool, response)
                wire_digest.update(bytes.fromhex(trace.result_sha256))
                with meters.stage("consumer_serialization"):
                    size = len(response.to_json().encode("ascii"))
                samples[tool.value]["ns"].append(trace.elapsed_ns)
                samples[tool.value]["bytes"].append(size)
                if not response.page or response.page.next_offset is None:
                    break
                args = {"offset": response.page.next_offset}

        for tool, args, expected in calls:
            with meters.stage("tool_warm"):
                repeated = session.call(tool, args)
            assert not repeated.error and session.traces[-1].result_sha256 == expected
        scope_id, ad_id = (first[ToolName.METRICS].data.items[0].scope_id,
                           first[ToolName.METRICS].data.items[0].ad_id)
        for tool in (ToolName.METRICS, ToolName.GUARDRAILS, ToolName.CONSTRAINTS):
            result = session.call(tool, {"scope_id": scope_id, "ad_id": ad_id, "limit": 1})
            assert result.error is None
            focused_sizes[tool.value].append(len(result.to_json().encode("ascii")))


def main():
    meters = Measurements()
    samples = defaultdict(lambda: defaultdict(list))
    focused_sizes = defaultdict(list)
    wire_digest = sha256()
    with meters.stage("cold_initialization"):
        dataset = Dataset(RELEASE, "december-2026-release")
        registries = [load_cases(dataset, mode=mode) for mode in InputMode]
        instant = perf_counter_ns()
        evidence = open_evidence(dataset)
        reader = evidence.__enter__()
        opened = (perf_counter_ns() - instant) / 1e6
        meters.instrument(reader)
    try:
        for registry in registries:
            direct_phases(dataset, registry, reader, meters)
            tool_phases(dataset, registry, reader, meters, samples, focused_sizes, wire_digest)
    finally:
        evidence.__exit__(None, None, None)
    all_ns = [n for sample in samples.values() for n in sample["ns"]]
    print(json.dumps({
        "sqlite": sqlite3.sqlite_version,
        "connection_startup_ms": round(opened, 3),
        "stages": meters.results(),
        "calls": len(all_ns),
        "tool_latency_ms": distribution(all_ns, 1e6),
        "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2),
        "ordered_response_digest": wire_digest.hexdigest(),
        "responses": {k: distribution(s["bytes"]) for k, s in sorted(samples.items())},
        "focused_responses": {k: distribution(values) for k, values in sorted(focused_sizes.items())},
    }, indent=2))


if __name__ == "__main__":
    main()
