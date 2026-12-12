"""Release-backed comparisons and isolated validation of request ingestion."""

from collections import Counter
from contextlib import contextmanager
import csv
from datetime import date, datetime
from decimal import Decimal
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.evidence import Database, Dataset, EvidenceError, EvidenceErrorCode
from agent.requests import InputMode, Objective, SecondaryOperator, load_cases


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "dataset"
HEADER = (
    "case_id", "campaign_id", "question", "as_of", "decision_deadline", "budget_usd",
    "objective", "success_event", "outcome_value_usd", "incentive_cost_usd",
    "secondary_metric", "secondary_operator", "secondary_limit_pct",
)
SCORED_NAME = "marketing_requests.csv"
SAMPLE_NAME = "sample_marketing_requests.csv"
BRIEF = """# Example client · Example campaign

- **Campaign ID** `campaign_A`

## What the campaign is about

Require matching inventory and a signed approval.

## Success criteria

- **Primary metric** Cost per credited fulfilled order.
- **Qualifying outcome** One fulfilled order for the exact cohort.

## Budget

- **Total budget** USD 100.25.
- **Testing allowance** Up to USD 30 of the total.
- **Decision deadline** Wait for the client approval window before acting.
"""


def request_row(**changes):
    return {
        "case_id": "case_A",
        "campaign_id": "campaign_A",
        "question": "Use only the approved format.",
        "as_of": "2026-12-01",
        "decision_deadline": "2026-12-03",
        "budget_usd": "25.10",
        "objective": "cost_per_outcome",
        "success_event": "Order_Fulfilled_exact",
        "outcome_value_usd": "",
        "incentive_cost_usd": "",
        "secondary_metric": "Review_Failure_7d",
        "secondary_operator": "<=",
        "secondary_limit_pct": "6.25",
        **changes,
    }


class ReleaseRequestTests(unittest.TestCase):
    def test_all_requests_and_briefs_agree_with_independent_source_read(self):
        # Use literal Markdown separators and the standard CSV dictionary reader
        # independently of the production parser.
        briefs = {}
        for path in sorted((RELEASE / "campaign_briefs").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            fields = {}
            for number, line in enumerate(text.splitlines(), 1):
                if line.startswith("- **"):
                    label, value = line[4:].split("** ", 1)
                    fields[label] = (value, number)
            campaign, _ = fields["Campaign ID"]
            key = campaign[1:-1]
            self.assertNotIn(key, briefs)
            briefs[key] = (path, text, fields)

        self.assertEqual(len(briefs), 30)
        dataset = Dataset(RELEASE, release_id="verified-release")
        seen, linked = set(), set()
        for mode, filename, total in ((InputMode.SCORED, SCORED_NAME, 500),
                                      (InputMode.SAMPLE, SAMPLE_NAME, 37)):
            with self.subTest(mode=mode):
                registry = load_cases(dataset, mode=mode)
                self.assertEqual(len(registry), total)
                self.assertEqual(set(registry.campaigns), set(briefs))
                for key, brief in registry.campaigns.items():
                    path, text, fields = briefs[key]
                    self.assertEqual(brief.source.path, path)
                    self.assertEqual(brief.source.relative_path, path.relative_to(RELEASE).as_posix())
                    self.assertEqual(brief.source.release_id, "verified-release")
                    self.assertEqual(brief.raw_text, text)
                    title = text.splitlines()[0][2:].split(" · ", 1)
                    self.assertEqual([brief.client, brief.title], title)
                    self.assertEqual(
                        {name: (field.value, field.line) for name, field in brief.fields.items()}, fields
                    )
                    self.assertEqual(brief.primary_metric, fields["Primary metric"][0])
                    self.assertEqual(brief.qualifying_outcome, fields["Qualifying outcome"][0])
                    self.assertEqual(brief.decision_deadline_text, fields["Decision deadline"][0])
                    self.assertEqual(brief.total_budget_usd, Decimal(fields["Total budget"][0][4:-1]))
                    self.assertEqual(
                        brief.testing_allowance_usd,
                        Decimal(fields["Testing allowance"][0].split()[3]),
                    )
                counts = Counter()
                with (RELEASE / filename).open(encoding="utf-8", newline="") as stream:
                    source_rows = csv.DictReader(stream)
                    for line, (case, raw) in enumerate(zip(registry, source_rows, strict=True), 2):
                        request = case.request
                        self.assertEqual(request.raw_values, raw)
                        self.assertIs(registry.case(raw["case_id"]), case)
                        self.assertNotIn(request.case_id, seen)
                        seen.add(request.case_id)
                        self.assertEqual(case.requirements.campaign_id, raw["campaign_id"])
                        self.assertIs(case.requirements, registry.campaign(raw["campaign_id"]))
                        linked.add(case.requirements.campaign_id)
                        self.assertEqual(
                            request.as_of, datetime.strptime(raw["as_of"], "%Y-%m-%d").date()
                        )
                        self.assertEqual(
                            request.decision_deadline,
                            datetime.strptime(raw["decision_deadline"], "%Y-%m-%d").date(),
                        )
                        for field in ("case_id", "campaign_id", "question", "objective",
                                      "success_event", "secondary_metric", "secondary_operator"):
                            self.assertEqual(getattr(request, field), raw[field])
                        for field in ("budget_usd", "secondary_limit_pct",
                                      "outcome_value_usd", "incentive_cost_usd"):
                            expected = Decimal(raw[field]) if raw[field] else None
                            self.assertEqual(getattr(request, field), expected)
                        self.assertEqual(case.budget_usd, Decimal(raw["budget_usd"]))
                        self.assertFalse(case.budget_conflict)
                        self.assertEqual(request.origin.source.relative_path, filename)
                        self.assertEqual(request.origin.source.release_id, "verified-release")
                        self.assertIs(request.origin.mode, mode)
                        self.assertEqual(
                            (request.origin.first_line, request.origin.last_line), (line, line)
                        )
                        if request.objective is Objective.NET_VALUE and request.outcome_value_usd is None:
                            counts["net_without_structured_value"] += 1
                self.assertEqual(counts["net_without_structured_value"], 16 if mode is InputMode.SCORED else 0)
        self.assertEqual(len(seen), 537)
        self.assertEqual(linked, briefs.keys())


class RequestFixtureTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "dataset"
        self.root.mkdir()
        (self.root / "campaign_briefs").mkdir()
        (self.root / "media").mkdir()
        for database in Database:
            # Ingestion validates registered paths and never queries SQLite.
            (self.root / f"{database.value}.sqlite").touch()
        self.write_brief()
        self.write_csv(request_row())
        self.write_csv(request_row(case_id="sample_case"), filename=SAMPLE_NAME)

    def write_brief(self, text=BRIEF, name="filename-unrelated-to-id.md"):
        path = self.root / "campaign_briefs" / name
        path.write_text(text, encoding="utf-8")
        return path

    def write_csv(self, *rows, filename=SCORED_NAME, header=HEADER):
        with (self.root / filename).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(
                (row[field] for field in header) if isinstance(row, dict) else row for row in rows
            )

    def load(self, *, mode=InputMode.SCORED):
        return load_cases(Dataset(self.root, release_id="fixture-release"), mode=mode)

    @contextmanager
    def error(self, code, *, source=None, message=None):
        with self.assertRaises(EvidenceError) as raised:
            yield
        self.assertEqual(raised.exception.code, code)
        if source is not None:
            self.assertEqual(raised.exception.source, source)
        if message is not None:
            self.assertIn(message, str(raised.exception))

    def test_case_order_exact_identity_and_one_parse_per_source(self):
        self.write_brief(
            BRIEF.replace("campaign_A", "campaign_B").replace("exact cohort", "different cohort"),
            "second.md",
        )
        self.write_csv(request_row(case_id="z"), request_row(case_id="a", campaign_id="campaign_B"),
                       request_row(case_id="b"))
        parsed = Counter()
        real_open = Path.open

        def record(path, *args, **kwargs):
            if kwargs.get("encoding") == "utf-8":
                parsed[path.relative_to(self.root).as_posix()] += 1
            return real_open(path, *args, **kwargs)

        with patch.object(Path, "open", record):
            registry = self.load()
            self.assertEqual([case.request.case_id for case in registry], ["z", "a", "b"])
            self.assertIs(registry.case("z").requirements, registry.case("b").requirements)
            self.assertIn("different cohort", registry.case("a").requirements.qualifying_outcome)
            self.assertIn("exact cohort", registry.case("z").requirements.qualifying_outcome)
        self.assertEqual(parsed, {
            SCORED_NAME: 1,
            "campaign_briefs/filename-unrelated-to-id.md": 1,
            "campaign_briefs/second.md": 1,
        })

    def test_scored_and_sample_modes_do_not_parse_inactive_csv(self):
        (self.root / SAMPLE_NAME).write_bytes(b"\xff")
        scored = self.load()
        self.assertEqual(scored.case("case_A").request.origin.mode, InputMode.SCORED)
        self.write_csv(request_row(), filename=SAMPLE_NAME)
        (self.root / SCORED_NAME).write_bytes(b"\xff")
        sample = self.load(mode=InputMode.SAMPLE)
        self.assertEqual(sample.case("case_A").request.origin.mode, InputMode.SAMPLE)
        self.assertEqual(sample.case("case_A").request.origin.source.relative_path, SAMPLE_NAME)
        with self.error(EvidenceErrorCode.UNKNOWN_CASE):
            sample.case("CASE_A")
        with self.error(EvidenceErrorCode.CONFIGURATION):
            self.load(mode="all")

    def test_question_line_span_and_exact_labels_are_preserved(self):
        question = 'Keep this copy, "Serve now".\nKeep the second line verbatim.'
        self.write_csv(
            request_row(question=question, secondary_operator=">="),
            request_row(case_id="next_case"),
        )
        registry = self.load()
        first = registry.case("case_A").request
        self.assertEqual(first.question, question)
        self.assertEqual((first.origin.first_line, first.origin.last_line), (2, 3))
        self.assertEqual(registry.case("next_case").request.origin.first_line, 4)
        self.assertEqual(first.success_event, "Order_Fulfilled_exact")
        self.assertEqual(first.secondary_metric, "Review_Failure_7d")
        self.assertIs(first.secondary_operator, SecondaryOperator.AT_LEAST)
        self.assertEqual(first.secondary_limit_pct, Decimal("6.25"))
        self.assertEqual(first.as_of, date(2026, 12, 1))
        self.assertEqual(first.decision_deadline, date(2026, 12, 3))

    def test_budget_precedence_zero_and_missing_economics(self):
        self.write_csv(
            request_row(budget_usd="0", incentive_cost_usd="0.00", secondary_limit_pct="100",
                        decision_deadline="2026-12-01"),
            request_row(case_id="reported_balance", budget_usd="110.25",
                        outcome_value_usd="12.345678901234567890"),
        )
        registry = self.load()
        zero = registry.case("case_A")
        self.assertEqual(zero.budget_usd, Decimal(0))
        self.assertEqual(zero.request.incentive_cost_usd, Decimal("0.00"))
        self.assertIsNone(zero.request.outcome_value_usd)
        self.assertEqual(zero.request.secondary_limit_pct, Decimal(100))
        self.assertFalse(zero.budget_conflict)
        high = registry.case("reported_balance")
        self.assertEqual(high.budget_usd, Decimal("110.25"))
        self.assertEqual(high.requirements.total_budget_usd, Decimal("100.25"))
        self.assertTrue(high.budget_conflict)
        self.assertEqual(high.request.outcome_value_usd, Decimal("12.345678901234567890"))
        self.assertIsNone(high.request.incentive_cost_usd)
        self.assertNotIn("Outcome value", high.requirements.fields)

    def test_unresolved_policy_is_preserved_from_both_sources(self):
        self.write_brief(BRIEF + "- **Approval** Hold the video until written approval arrives.\n")
        self.write_csv(request_row(question="Can we use the video now under the possible exception?"))
        case = self.load().case("case_A")
        self.assertIn("possible exception", case.request.question)
        self.assertEqual(case.requirements.fields["Approval"].value,
                         "Hold the video until written approval arrives.")
        self.assertIn("client approval window", case.requirements.decision_deadline_text)

    def test_duplicate_case_identifies_both_lines(self):
        self.write_csv(request_row(), request_row())
        with self.error(EvidenceErrorCode.DUPLICATE_CASE, source=SCORED_NAME,
                        message="line 3: duplicate case 'case_A' (first seen at line 2)"):
            self.load()

    def test_missing_header_short_extra_and_malformed_csv(self):
        self.write_csv(request_row(), header=HEADER[:-1])
        with self.error(EvidenceErrorCode.INVALID_REQUEST, source=SCORED_NAME,
                        message="line 1: invalid request header (missing columns secondary_limit_pct)"):
            self.load()
        for row in (["short"], ["extra"] * 14):
            with self.subTest(length=len(row)):
                self.write_csv(row)
                with self.error(EvidenceErrorCode.INVALID_REQUEST, source=SCORED_NAME,
                                message=f"line 2: expected 13 columns, found {len(row)}"):
                    self.load()
        (self.root / SCORED_NAME).write_text(",".join(HEADER) + '\n"unterminated', encoding="utf-8")
        with self.error(EvidenceErrorCode.INVALID_REQUEST, source=SCORED_NAME, message="line 2"):
            self.load()

    def test_invalid_required_fields_dates_and_numeric_values(self):
        cases = {
            "budget_usd": ("", "-1", "NaN", "Infinity", "1,25"),
            "secondary_limit_pct": ("101", "-0.1", "8%"),
            "outcome_value_usd": ("sNaN", "-1"),
            "incentive_cost_usd": ("-Infinity",),
            "as_of": ("20261201", "2026-02-30", "2026-12-01T12:00:00"),
            "decision_deadline": ("2026-11-30", "2026-99-01"),
            "secondary_operator": ("<", "="),
            "objective": ("clicks",),
            "question": (" ",),
            "success_event": ("",),
        }
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.write_csv(request_row(**{field: value}))
                    with self.error(EvidenceErrorCode.INVALID_REQUEST, source=SCORED_NAME, message=field):
                        self.load()

    def test_unknown_campaign_exact_lookup_and_missing_brief(self):
        self.write_csv(request_row(campaign_id="CAMPAIGN_A"))
        with self.error(EvidenceErrorCode.UNKNOWN_CAMPAIGN, source=SCORED_NAME,
                        message="line 2: case 'case_A'"):
            self.load()
        self.write_csv(request_row())
        registry = self.load()
        with self.error(EvidenceErrorCode.UNKNOWN_CAMPAIGN):
            registry.campaign("CAMPAIGN_A")
        (self.root / "campaign_briefs" / "filename-unrelated-to-id.md").unlink()
        with self.error(EvidenceErrorCode.UNKNOWN_CAMPAIGN, source=SCORED_NAME):
            self.load()

    def test_duplicate_embedded_campaign_id_is_rejected(self):
        self.write_brief(name="second-campaign.md")
        with self.error(EvidenceErrorCode.DUPLICATE_CAMPAIGN,
                        source="campaign_briefs/second-campaign.md", message="campaign_A"):
            self.load()

    def test_ambiguous_or_malformed_brief_fields_are_rejected(self):
        for text, message in (
            (BRIEF + "\n- **Campaign ID** `campaign_B`\n", "ambiguous 'Campaign ID'"),
            (BRIEF.replace("`campaign_A`", "`campaign_A campaign_B`"), "one identifier"),
            (BRIEF.replace("**Qualifying outcome**", "**Other context**"), "Qualifying outcome"),
            (BRIEF.replace("USD 100.25", "USD NaN"), "Total budget"),
        ):
            with self.subTest(message=message):
                self.write_brief(text)
                with self.error(EvidenceErrorCode.INVALID_BRIEF, message=message):
                    self.load()

    def test_discovery_uses_existing_path_guard(self):
        outside = self.root.parent / "outside-brief.md"
        outside.write_text(BRIEF, encoding="utf-8")
        try:
            (self.root / "campaign_briefs" / "escape.md").symlink_to(outside)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Symlinks unavailable: {error}")
        with self.error(EvidenceErrorCode.UNSAFE_PATH, source="campaign_briefs/escape.md"):
            self.load()

    def test_isolated_runtime_has_no_worked_answers_or_analysis_jsons(self):
        isolated = self.root.parent
        module_root = isolated / "code" / "agent"
        module_root.mkdir(parents=True)
        for filename in ("evidence.py", "requests.py"):
            shutil.copyfile(ROOT / "code" / "agent" / filename, module_root / filename)
        self.assertFalse((isolated / "analysis").exists())
        self.assertFalse((self.root / "sample_output.csv").exists())
        self.assertFalse((self.root / "output.csv").exists())
        checked = subprocess.run(
            [sys.executable, "-c",
             "from pathlib import Path; from agent.evidence import Dataset; "
             "from agent.requests import load_cases, InputMode; "
             "dataset = Dataset(Path.cwd() / 'dataset'); "
             "assert load_cases(dataset).case('case_A').budget_usd > 0; "
             "assert load_cases(dataset, mode=InputMode.SAMPLE).case('sample_case')"],
            cwd=isolated,
            env={**os.environ, "PYTHONPATH": str(module_root.parent), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
