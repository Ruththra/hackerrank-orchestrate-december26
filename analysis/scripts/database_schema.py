"""Extract SQLite metadata and local evidence without writing to the release databases."""

import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset"
OUTPUT = ROOT / "analysis/outputs/database_schema.json"

CATEGORIES = {
    "ab_tests": (),
    "ad_limits": (),
    "ads": ("campaign_id", "ad_source", "brand", "cta"),
    "case_scopes": (
        "country", "region", "audience", "platform", "channel", "device",
        "os", "language", "age_band", "eligible",
    ),
    "delivery_report": (),
    "outcome_reports": ("event", "stage"),
    "secondary_reports": ("metric", "window_days"),
    "video_segment_metrics": (),
}

MEDIA_SQL = "SELECT ad_id, campaign_id, ad_source, brand, media_path FROM ads ORDER BY ad_id"

EVIDENCE = {
    "ab_tests": {
        "comparison_counts": """
            SELECT COUNT(DISTINCT comparison_id) AS comparisons,
                   COUNT(DISTINCT arm_id) AS arm_ids,
                   COUNT(DISTINCT delivery_id) AS deliveries
            FROM ab_tests""",
        "example_comparison": """
            SELECT * FROM ab_tests WHERE comparison_id = 'ab-test_01'
            ORDER BY arm_id, delivery_id""",
    },
    "ad_limits": {
        "effective_vs_reported": """
            SELECT COUNT(*) FILTER (WHERE effective_on > reported_on) AS effective_later,
                   COUNT(*) FILTER (WHERE effective_on = reported_on) AS same_day,
                   COUNT(*) FILTER (WHERE effective_on < reported_on) AS reported_later,
                   COUNT(*) FILTER (WHERE max_spend_usd IS NULL) AS capacity_only,
                   COUNT(*) FILTER (WHERE remaining_capacity IS NULL) AS spend_only,
                   COUNT(*) FILTER (WHERE max_spend_usd IS NOT NULL
                                      AND remaining_capacity IS NOT NULL) AS both_limits
            FROM ad_limits""",
        "example_limit_versions": """
            SELECT * FROM ad_limits WHERE (scope_id, ad_id) = (
                SELECT scope_id, ad_id FROM ad_limits
                GROUP BY scope_id, ad_id HAVING COUNT(*) > 1
                ORDER BY scope_id, ad_id LIMIT 1
            ) ORDER BY effective_on, reported_on, limit_id LIMIT 5""",
    },
    "ads": {
        "source_summary": """
            SELECT ad_source, COUNT(*) AS ads, SUM(media_path = '') AS empty_media_path,
                   SUM(ad_copy IS NULL) AS null_copy, SUM(cta IS NULL) AS null_cta
            FROM ads GROUP BY ad_source ORDER BY ad_source""",
    },
    "case_scopes": {
        "example_peer_scope": """
            SELECT * FROM case_scopes WHERE case_id IS NULL ORDER BY scope_id LIMIT 1""",
    },
    "delivery_report": {
        "example_deliveries": """
            SELECT * FROM delivery_report WHERE delivery_id IN ('delivery_01', 'delivery_02')
            ORDER BY delivery_id""",
    },
    "outcome_reports": {
        "repeated_event_grains": """
            SELECT COUNT(*) AS groups, COALESCE(SUM(n), 0) AS rows_in_groups FROM (
                SELECT COUNT(*) AS n FROM outcome_reports
                GROUP BY delivery_id, event HAVING COUNT(*) > 1
            )""",
        "example_pending_and_settled": """
            SELECT * FROM outcome_reports WHERE (delivery_id, event) = (
                SELECT delivery_id, event FROM outcome_reports
                GROUP BY delivery_id, event
                HAVING COUNT(*) FILTER (WHERE settles_on IS NOT NULL) > 0
                   AND COUNT(count) > 0
                ORDER BY delivery_id, event LIMIT 1
            ) ORDER BY reported_on, report_id LIMIT 8""",
        "example_deliveries": """
            SELECT * FROM outcome_reports WHERE delivery_id IN ('delivery_01', 'delivery_02')
            ORDER BY delivery_id, reported_on, event""",
    },
    "secondary_reports": {
        "repeated_metric_grains": """
            SELECT COUNT(*) AS groups, COALESCE(SUM(n), 0) AS rows_in_groups FROM (
                SELECT COUNT(*) AS n FROM secondary_reports
                GROUP BY delivery_id, metric HAVING COUNT(*) > 1
            )""",
        "example_pending_and_settled": """
            SELECT * FROM secondary_reports WHERE (delivery_id, metric) = (
                SELECT delivery_id, metric FROM secondary_reports
                GROUP BY delivery_id, metric
                HAVING COUNT(*) FILTER (WHERE settles_on IS NOT NULL) > 0
                   AND COUNT(numerator) > 0
                ORDER BY delivery_id, metric LIMIT 1
            ) ORDER BY reported_on, report_id LIMIT 8""",
        "example_deliveries": """
            SELECT * FROM secondary_reports WHERE delivery_id IN ('delivery_01', 'delivery_02')
            ORDER BY delivery_id, reported_on, metric""",
    },
    "video_segment_metrics": {
        "example_adjacent_intervals": """
            SELECT * FROM video_segment_metrics WHERE delivery_id = 'delivery_03'
            ORDER BY segment_start_ms, segment_end_ms, reported_on, segment_report_id""",
        "repeated_interval_grains": """
            SELECT COUNT(*) AS groups, COALESCE(SUM(n), 0) AS rows_in_groups FROM (
                SELECT COUNT(*) AS n FROM video_segment_metrics
                GROUP BY delivery_id, segment_start_ms, segment_end_ms HAVING COUNT(*) > 1
            )""",
    },
}


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


def profile_column(read, table, column, categorical):
    name = identifier(column["name"])
    storage = read(f"""SELECT typeof({name}) AS storage_type, COUNT(*) AS rows
        FROM {table} GROUP BY typeof({name}) ORDER BY storage_type""")
    profile = {
        "storage_types": storage,
        **read(f"""SELECT COUNT(DISTINCT {name}) AS distinct_non_null,
            COUNT(*) FILTER (WHERE {name} IS NULL) AS null_rows,
            COUNT(*) FILTER (WHERE {name} = '') AS empty_string_rows FROM {table}""")[0],
    }
    if categorical:
        profile["values"] = read(f"""SELECT {name} AS value, COUNT(*) AS rows
            FROM {table} GROUP BY {name} ORDER BY rows DESC, value""")
    if column["name"].endswith(("_date", "_on")):
        dates = read(f"""SELECT {name} AS value, COUNT(*) AS rows FROM {table}
            WHERE {name} IS NOT NULL GROUP BY {name} ORDER BY value""")
        invalid_dates = []
        for entry in dates:
            value = entry["value"]
            try:
                valid = date.fromisoformat(value).isoformat() == value
            except (TypeError, ValueError):
                valid = False
            if not valid:
                invalid_dates.append(value)
        profile["date_range"] = {
            "minimum": dates[0]["value"] if dates else None,
            "maximum": dates[-1]["value"] if dates else None,
            "invalid_iso_calendar_dates": invalid_dates,
        }
    return profile


def inspect_media(rows):
    released = {p.relative_to(DATASET).as_posix() for p in (DATASET / "media").rglob("*") if p.is_file()}
    for row in rows:
        row["paths"] = row["media_path"].splitlines()
    referenced = {value for row in rows for value in row["paths"]}
    return {
        "ads": rows,
        "referenced_paths": sorted(referenced),
        "missing_paths": sorted(referenced - released),
        "unreferenced_release_paths": sorted(released - referenced),
        "unsafe_or_non_media_paths": sorted(
            value for value in referenced
            if not value.startswith("media/") or ".." in PurePosixPath(value).parts
        ),
    }


def inspect_database(path):
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        queries = []

        def read(sql, parameters=()):
            queries.append({"sql": sql.strip(), "parameters": list(parameters)})
            return [dict(row) for row in connection.execute(sql, parameters)]

        objects = read("SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name")
        tables = {}
        for obj in objects:
            if obj["type"] != "table":
                continue
            name = obj["name"]
            table = identifier(name)
            columns = read("SELECT * FROM pragma_table_xinfo(?) ORDER BY cid", (name,))
            primary_key = [col["name"] for col in sorted(columns, key=lambda col: col["pk"]) if col["pk"]]
            order = ", ".join(map(identifier, primary_key)) or "rowid"
            row_count = read(f"SELECT COUNT(*) AS rows FROM {table}")[0]["rows"]
            indexes = read("SELECT * FROM pragma_index_list(?) ORDER BY name", (name,))
            for index in indexes:
                index["columns"] = read(
                    "SELECT * FROM pragma_index_xinfo(?) ORDER BY seqno", (index["name"],)
                )
            for col in columns:
                col["profile"] = profile_column(read, table, col, col["name"] in CATEGORIES[name])
            offsets = sorted({0, row_count // 2, row_count - 1}) if row_count else ()
            tables[name] = {
                "columns": columns,
                "primary_key": primary_key,
                "foreign_keys": read("SELECT * FROM pragma_foreign_key_list(?) ORDER BY id, seq", (name,)),
                "indexes": indexes,
                "row_count": row_count,
                "samples": [
                    row for offset in offsets for row in read(
                        f"SELECT * FROM {table} ORDER BY {order} LIMIT 1 OFFSET ?", (offset,)
                    )
                ],
                "evidence": {key: read(sql) for key, sql in EVIDENCE.get(name, {}).items()},
            }
        result = {
            "path": path.relative_to(ROOT).as_posix(),
            "objects": objects,
            "tables": tables,
            "queries": queries,
        }
        if path.stem == "ads":
            result["media_references"] = inspect_media(read(MEDIA_SQL))
        return result


def main():
    paths = sorted(DATASET.glob("*.sqlite"))
    if {path.stem for path in paths} != CATEGORIES.keys():
        raise ValueError("Database files differ from the expected release inventory")
    databases = [inspect_database(path) for path in paths]
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump({"sqlite_version": sqlite3.sqlite_version, "databases": databases},
                  handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    print(f"Wrote {len(databases)} databases to {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
