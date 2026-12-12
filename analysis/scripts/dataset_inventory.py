"""Inventory kickoff files without querying database tables."""

import csv
import hashlib
import io
import json
import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET = REPO_ROOT / "dataset"
OUTPUT = REPO_ROOT / "analysis" / "outputs" / "dataset_inventory.json"

RESOURCES = {
    "marketing_requests.csv": ("scored_requests", "Scored campaign decisions"),
    "sample_marketing_requests.csv": ("sample_requests", "Development requests"),
    "sample_output.csv": ("worked_examples", "Worked allocation plans"),
    "output.csv": ("submission_template", "Required CSV column order"),
    "output_json.md": ("field_guide", "JSON field definitions and examples"),
    "ab_tests.sqlite": ("completed_comparisons", "Recorded designs and arm deliveries"),
    "ad_limits.sqlite": ("ad_constraints", "Ad-specific spend and fulfillment limits"),
    "ads.sqlite": ("ad_catalog", "Client and peer copy, calls to action, and media paths"),
    "case_scopes.sqlite": ("scope_constraints", "Placement context, eligibility, and scope caps"),
    "delivery_report.sqlite": ("delivery_history", "Ad delivery, engagement, and spend"),
    "outcome_reports.sqlite": ("primary_outcomes", "Funnel and outcome snapshots"),
    "secondary_reports.sqlite": ("secondary_outcomes", "Secondary counts and review windows"),
    "video_segment_metrics.sqlite": ("segment_engagement", "Video playback and CTA engagement"),
}

FORMATS = {
    ".csv": ("CSV", "text/csv"),
    ".md": ("Markdown", "text/markdown"),
    ".sqlite": ("SQLite", "application/vnd.sqlite3"),
    ".jpg": ("JPEG", "image/jpeg"),
    ".mp4": ("MP4", "video/mp4"),
}

CAMPAIGN_ID = re.compile(r"^- \*\*Campaign ID\*\* `(campaign_\d+)`$", re.MULTILINE)
MEDIA_NUMBER = re.compile(r"(?:^|-)(\d{10,})(?=-|$)")
MEDIA_SEQUENCE = re.compile(r"-(\d{2})$")


def describe_file(path):
    relative = path.relative_to(DATASET)
    file_format, media_type = FORMATS[path.suffix]
    data = path.read_bytes()
    if not data:
        raise ValueError(f"Empty source file: {relative}")

    record = {
        "path": path.relative_to(REPO_ROOT).as_posix(),
        "format": file_format,
        "media_type": media_type,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    if len(relative.parts) == 1:
        record["role"], record["purpose"] = RESOURCES[relative.name]
    elif relative.parts[0] == "campaign_briefs" and file_format == "Markdown":
        record.update(role="campaign_brief", purpose="Campaign goal and success criteria")
    elif len(relative.parts) == 3 and relative.parts[0] == "media":
        if file_format not in {"JPEG", "MP4"}:
            raise ValueError(f"Unexpected media format: {relative}")
        record.update(
            role="creative_image" if file_format == "JPEG" else "creative_video",
            purpose="Supplied creative evidence",
            folder_slug=relative.parts[1],
            filename_numeric_tokens=MEDIA_NUMBER.findall(path.stem),
        )
        sequence = MEDIA_SEQUENCE.search(path.stem)
        if sequence:
            record["filename_sequence_suffix"] = sequence[1]
    else:
        raise ValueError(f"Unclassified source file: {relative}")

    if file_format == "CSV":
        reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
        header = next(reader)
        rows = list(reader)
        if any(len(row) != len(header) for row in rows):
            raise ValueError(f"CSV record width mismatch: {relative}")
        record.update(columns=header, data_rows=len(rows))
    elif file_format == "Markdown":
        text = data.decode("utf-8")
        if record["role"] == "campaign_brief":
            campaign_ids = CAMPAIGN_ID.findall(text)
            if len(campaign_ids) != 1:
                raise ValueError(f"Expected one campaign ID in {relative}")
            record.update(campaign_id=campaign_ids[0], title=text.splitlines()[0].removeprefix("# "))
    elif file_format == "SQLite" and not data.startswith(b"SQLite format 3\0"):
        raise ValueError(f"Invalid SQLite signature: {relative}")
    elif file_format == "JPEG" and not data.startswith(b"\xff\xd8\xff"):
        raise ValueError(f"Invalid JPEG signature: {relative}")
    elif file_format == "MP4" and data[4:8] != b"ftyp":
        raise ValueError(f"Missing MP4 file type box: {relative}")
    return record


def main():
    paths = sorted(DATASET.rglob("*"), key=lambda path: path.as_posix())
    files = [describe_file(path) for path in paths if path.is_file()]
    inventory = {
        "path_base": "repository_root",
        "file_count": len(files),
        "size_bytes": sum(file["size_bytes"] for file in files),
        "files": files,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(inventory, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    print(f"Wrote {len(files)} records to {OUTPUT.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
