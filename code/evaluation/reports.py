"""Render one verdict per case and account for measured provider usage."""

from collections import Counter, defaultdict
from decimal import Decimal

from agent.provider import TokenUsage

from .correction import action_for


def _cell(value):
    return str(value).replace("|", "&#124;").replace("\r", " ").replace("\n", " ").replace("<", "&lt;")


def render_verdicts(verdicts, *, cohort, release_id):
    counts = Counter(v.status for v in verdicts)
    lines = ["# Evaluation", "", f"Cohort: {_cell(cohort)}  ", f"Release: {_cell(release_id)}  ",
             f"Cases: {len(verdicts)} · PASS {counts['PASS']} · REVIEW {counts['REVIEW']} · FAIL {counts['FAIL']}", "",
             "| Case | Evidence | Reasoning | Decision | Verdict | Action | Findings |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for verdict in verdicts:
        findings = "; ".join(f"{f.code}: {f.detail}" for f in verdict.findings) or "—"
        fields = (verdict.case_id, *(verdict.dimension(d) for d in ("Evidence", "Reasoning", "Decision")),
                  verdict.status, action_for(verdict), findings)
        lines.append("| " + " | ".join(map(_cell, fields)) + " |")
    return "\n".join(lines) + "\n"


def _usage(entries, model, allow_cost):
    categories = Counter()
    reported = 0
    costs = []
    for entry in entries:
        if entry is None:
            continue
        try:
            usage = TokenUsage(**entry)
        except (TypeError, ValueError):
            continue
        reported += 1
        categories["input"] += usage.input_tokens
        categories["output"] += usage.output_tokens
        categories["total"] += usage.total_tokens
        categories["cached"] += usage.cached_input_tokens or 0
        categories["thinking"] += usage.thinking_tokens or 0
        categories["tool"] += usage.tool_input_tokens or 0
        cost = usage.estimated_cost(model) if allow_cost else None
        if model == "gemini-3-flash-preview" and not allow_cost:
            input_bound = usage.input_tokens + (usage.tool_input_tokens or 0)
            cost = (Decimal(input_bound) + 3 * max(0, usage.total_tokens - input_bound)) / 1_000_000
        if cost is not None:
            costs.append(cost)
    return reported, categories, costs


def render_usage(traces, *, cohort, total_cases, judge=None, superseded=(), judge_records=()):
    rows = defaultdict(lambda: [0, []])
    cache = 0
    incomplete_logs = 0
    for trace in (*traces.values(), *superseded):
        provider, configured = trace.get("provider") or "unknown", trace.get("model") or "unknown"
        events = trace.get("events", ())
        turns = {}
        for event in events:
            if event.get("type") == "provider_attempt":
                attempt = event.get("attempt")
                if type(attempt) is not dict:
                    incomplete_logs += 1
                    continue
                model = attempt.get("model") or configured
                rows["agent", provider, model][1].append(attempt.get("usage"))
                turns.setdefault(event.get("model_call"), model)
            elif event.get("type") == "tool":
                cache += event.get("cache_hit") is True
                attempts = event.get("provider_attempts", ())
                if not isinstance(attempts, (tuple, list)) or any(type(a) is not dict for a in attempts):
                    incomplete_logs += 1
                    continue
                for attempt in attempts:
                    if attempt.get("cache_hit") or attempt.get("error") in (
                        "authorized_cost_limit", "media_provider_cooldown"
                    ):
                        continue
                    model = attempt.get("response_model") or attempt.get("model_id") or "unknown"
                    row = rows["media", "gemini", model]
                    row[0] += 1
                    row[1].append(attempt.get("usage"))
        for model in turns.values():
            rows["agent", provider, model][0] += 1
        count = trace.get("usage", {}).get("model_calls")
        if type(count) is not int or count < len(turns):
            incomplete_logs += 1
        elif count > len(turns):
            rows["agent", provider, configured][0] += count - len(turns)
            incomplete_logs += 1
    if judge and judge.calls:
        from dataclasses import asdict

        rows["judge", judge.model.provider, judge.model.model] = [judge.calls, [
            asdict(a.usage) if a.usage is not None else None for a in judge.attempts]]
    for judge_run in judge_records:
        row = rows["judge", judge_run["provider"], judge_run["model"]]
        row[0] += judge_run["calls"]
        row[1].extend(a.get("usage") for a in judge_run["attempts"])
    lines = ["# Usage report", "", f"Cohort: {_cell(cohort)}  ",
             f"Requests: {total_cases} · Final run traces: {len(traces)} · Superseded runs: {len(superseded)}  ",
             f"Media cache hits: {cache} · Judge cache hits: {judge.cache_hits if judge else 0}", "",
             "| Use | Provider | Model | Calls | Attempts | Usage reported | Input | Output | Total | Cached input | Thinking | Tool input | Estimated USD |",
             "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    totals = Counter()
    call_total = attempt_total = usage_total = cost_records = 0
    subtotal = Decimal(0)
    for (kind, provider, model), (calls, entries) in sorted(rows.items()):
        known, tokens, costs = _usage(entries, model, provider not in ("mock", "scripted", "unknown") and kind != "media")
        totals.update(tokens)
        call_total += calls
        attempt_total += len(entries)
        usage_total += known
        cost_records += len(costs)
        subtotal += sum(costs, Decimal(0))
        values = (kind, provider, model, calls, len(entries), known,
                  *(tokens[k] if known else "unknown" for k in ("input", "output", "total", "cached", "thinking", "tool")),
                  sum(costs, Decimal(0)) if costs else "unknown")
        lines.append("| " + " | ".join(map(_cell, values)) + " |")
    complete = len(traces) == total_cases and not incomplete_logs and usage_total == attempt_total
    cost_complete = complete and cost_records == attempt_total
    lines.extend(("", f"Recorded calls: {call_total} · Attempts: {attempt_total} · Token reports: {usage_total}",
                  f"Reported input/output/total tokens: {totals['input']} / {totals['output']} / {totals['total']}",
                  f"Total tokens per request: {totals['total']/total_cases:.2f}" if complete and total_cases
                  else f"Total tokens per request: unknown (reported minimum: "
                       f"{totals['total']/total_cases:.2f})" if total_cases else "Total tokens per request: unknown",
                  f"Estimated total USD: {subtotal}" if cost_complete else
                  f"Estimated total USD: unknown (priced-attempt subtotal: {subtotal})",
                  f"Estimated USD per request: {subtotal/total_cases:.8f}" if cost_complete and total_cases
                  else f"Estimated USD per request: unknown (priced-attempt subtotal per request: "
                       f"{subtotal/total_cases:.8f})" if total_cases else "Estimated USD per request: unknown"))
    if any(key[0] == "media" and key[2] == "gemini-3-flash-preview" for key in rows):
        lines.append("Gemini cost uses the published audio input rate for all input because modality splits "
                     "are unavailable. Output includes thinking. The subtotal is conservative for reported attempts.")
    if not complete:
        lines.append("Usage is incomplete for this cohort. Aggregates include reported counts only.")
    if not rows:
        lines.append("No provider attempts recorded.")
    return "\n".join(lines) + "\n"


def write_reports(directory, verdicts, traces, *, cohort, release_id, judge=None, superseded=(), judge_records=()):
    directory.mkdir(parents=True, exist_ok=True)
    files = {"evaluation.md": render_verdicts(verdicts, cohort=cohort, release_id=release_id),
             "usage_report.md": render_usage(traces, cohort=cohort, total_cases=len(verdicts),
                                             judge=judge, superseded=superseded, judge_records=judge_records)}
    if any((directory / name).exists() for name in files):
        raise FileExistsError("Use a fresh report directory")
    for name, content in files.items():
        with (directory / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
