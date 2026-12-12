"""Production data access checks. All mutation attempts use temporary fixtures."""

from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
import os
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.evidence import Database, Dataset, EvidenceError, EvidenceErrorCode, open_evidence


RELEASE = Path(__file__).resolve().parents[1] / "dataset"
EXPECTED_DATABASES = {
    "ads": ("main", "ad_id", 221),
    "case_scopes": ("case_scopes", "scope_id", 1239),
    "delivery_report": ("delivery_report", "delivery_id", 2155),
    "outcome_reports": ("outcome_reports", "report_id", 4571),
    "secondary_reports": ("secondary_reports", "report_id", 2193),
    "ad_limits": ("ad_limits", "limit_id", 792),
    "ab_tests": ("ab_tests", "comparison_id", 210),
    "video_segment_metrics": ("video_segment_metrics", "segment_report_id", 594),
}


def release_snapshot():
    return {
        path.relative_to(RELEASE).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in RELEASE.rglob("*")
        if path.is_file()
    }


def setUpModule():
    before = release_snapshot()
    unittest.TestCase().assertEqual(len(before), 131)
    unittest.addModuleCleanup(lambda: unittest.TestCase().assertEqual(release_snapshot(), before))


class ErrorAssertions(unittest.TestCase):
    @contextmanager
    def error(self, code, source=None):
        with self.assertRaises(EvidenceError) as failure:
            yield
        self.assertEqual(failure.exception.code, code)
        if source is not None:
            self.assertEqual(failure.exception.source, source)


class ReleaseTests(ErrorAssertions):
    def test_release_schema_and_counts(self):
        dataset = Dataset(RELEASE, release_id="release-under-test")
        self.assertEqual({member.value for member in Database}, set(EXPECTED_DATABASES))
        with open_evidence(dataset) as reader:
            for table, (alias, key, count) in EXPECTED_DATABASES.items():
                with self.subTest(table=table):
                    source = dataset.database_file(Database(table))
                    self.assertEqual(source.relative_path, f"{table}.sqlite")
                    self.assertEqual(source.release_id, "release-under-test")
                    self.assertEqual((source.database.alias, source.database.table), (alias, table))
                    row, = reader.query(f'SELECT count("{key}") AS total FROM "{alias}"."{table}"')
                    self.assertIsInstance(row, sqlite3.Row)
                    self.assertEqual(row["total"], count)

    def test_all_catalog_media_references_resolve(self):
        dataset = Dataset(RELEASE)
        with open_evidence(dataset) as reader:
            rows = reader.query("SELECT media_path FROM main.ads ORDER BY ad_id")
        paths = {path for row in rows for path in row["media_path"].splitlines() if path}
        self.assertEqual(len(paths), 88)
        for path in sorted(paths):
            with self.subTest(path=path):
                self.assertEqual(dataset.media(path).relative_path, path)


class TemporaryDatasetTests(ErrorAssertions):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.scratch = Path(temporary.name)
        filename = "dataset space # % ü" + (" ?" if os.name != "nt" else "")
        self.root = self.scratch / filename
        self.root.mkdir()
        for name in EXPECTED_DATABASES:
            shutil.copyfile(RELEASE / f"{name}.sqlite", self.root / f"{name}.sqlite")
        for name in ("marketing_requests.csv", "sample_marketing_requests.csv", "sample_output.csv"):
            (self.root / name).write_text("fixture\n", encoding="utf-8")
        (self.root / "campaign_briefs").mkdir()
        (self.root / "media").mkdir()

    def change_database(self, database, statements):
        path = self.root / f"{database}.sqlite"
        with closing(sqlite3.connect(path)) as connection:
            for sql in statements:
                connection.execute(sql)
            connection.commit()

    @contextmanager
    def track_connections(self, *, factory=sqlite3.Connection):
        actual_connect = sqlite3.connect
        opened = []

        def track(*args, **kwargs):
            connection = actual_connect(*args, factory=factory, **kwargs)
            opened.append(connection)
            return connection

        with patch("agent.evidence.sqlite3.connect", side_effect=track):
            yield opened

    def assert_closed(self, connection):
        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
            connection.execute("SELECT 1")

    def assert_initialization_error(self, code, source=None):
        with self.error(code, source):
            with open_evidence(Dataset(self.root)):
                self.fail("Initialization yielded a reader for a rejected dataset")

    def snapshot_databases(self):
        return {path.name: path.read_bytes() for path in self.root.glob("*.sqlite*")}

    def test_fixed_aliases_and_uri_read_only_without_query_only(self):
        dataset = Dataset(self.root)
        before = self.snapshot_databases()
        with self.track_connections() as connections:
            with open_evidence(dataset):
                connection, = connections
                # This fixture temporarily removes both SQL-layer protections to test URI mode.
                connection.set_authorizer(None)
                self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
                aliases = {row["name"]: Path(row["file"]) for row in connection.execute(
                    "PRAGMA database_list"
                )}
                self.assertEqual(aliases, {
                    alias: self.root / f"{table}.sqlite"
                    for table, (alias, _, _) in EXPECTED_DATABASES.items()
                })
                connection.execute("PRAGMA query_only = OFF")
                self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 0)
                for table, (alias, key, _) in EXPECTED_DATABASES.items():
                    with self.subTest(table=table):
                        with self.assertRaises(sqlite3.OperationalError) as failure:
                            connection.execute(f'UPDATE "{alias}"."{table}" SET "{key}" = "{key}"')
                        self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_READONLY)
            self.assert_closed(connection)
        self.assertEqual(before, self.snapshot_databases())

    def test_closes_after_success_and_body_error_and_allows_fresh_runs(self):
        with self.track_connections() as connections:
            dataset = Dataset(self.root)
            with open_evidence(dataset) as old_reader:
                for _ in range(3):
                    self.assertEqual(old_reader.query("SELECT 7 AS value")[0]["value"], 7)
                    self.assertEqual(len(connections), 1)
            self.assert_closed(connections[0])
            with self.error(EvidenceErrorCode.QUERY_FAILED):
                old_reader.query("SELECT 7")
            with self.assertRaisesRegex(RuntimeError, "body failed"):
                with open_evidence(dataset):
                    raise RuntimeError("body failed")
            self.assert_closed(connections[1])
            self.assertEqual(len(connections), 2)

    def test_closes_after_late_attachment_schema_failure(self):
        self.change_database("video_segment_metrics", ["DROP TABLE video_segment_metrics"])
        with self.track_connections() as connections:
            self.assert_initialization_error(
                EvidenceErrorCode.MISSING_TABLE, "video_segment_metrics.sqlite"
            )
        connection, = connections
        self.assert_closed(connection)

    def test_regular_table_validation(self):
        self.change_database("ads", [
            "ALTER TABLE ads RENAME TO catalog",
            "CREATE VIEW ads AS SELECT * FROM catalog",
        ])
        self.assert_initialization_error(EvidenceErrorCode.INCOMPATIBLE_SCHEMA, "ads.sqlite")

    def test_missing_database_is_not_created(self):
        path = self.root / "ad_limits.sqlite"
        path.unlink()
        self.assert_initialization_error(EvidenceErrorCode.MISSING_SOURCE, "ad_limits.sqlite")
        self.assertFalse(path.exists())

    def test_invalid_database_header_in_main_and_attachment(self):
        for table in ("ads", "outcome_reports"):
            with self.subTest(table=table):
                path = self.root / f"{table}.sqlite"
                path.write_bytes(b"This is not a SQLite database")
                self.assert_initialization_error(
                    EvidenceErrorCode.INVALID_DATABASE, path.name
                )
                shutil.copyfile(RELEASE / path.name, path)

    def test_corrupt_database_with_valid_header(self):
        path = self.root / "secondary_reports.sqlite"
        path.write_bytes(path.read_bytes()[:200])
        self.assert_initialization_error(EvidenceErrorCode.INVALID_DATABASE, path.name)

    def test_missing_required_column(self):
        self.change_database("ads", ["ALTER TABLE ads RENAME COLUMN cta TO other_cta"])
        self.assert_initialization_error(EvidenceErrorCode.MISSING_COLUMN, "ads.sqlite")

    def test_incompatible_declared_column_type(self):
        self.change_database("ads", [
            "ALTER TABLE ads RENAME COLUMN cta TO other_cta",
            "ALTER TABLE ads ADD COLUMN cta INTEGER",
        ])
        self.assert_initialization_error(EvidenceErrorCode.INCOMPATIBLE_SCHEMA, "ads.sqlite")

    def test_missing_snapshot_unique_key(self):
        self.change_database("secondary_reports", [
            "DROP TABLE secondary_reports",
            """CREATE TABLE secondary_reports (
                report_id TEXT NOT NULL PRIMARY KEY, delivery_id TEXT NOT NULL, metric TEXT NOT NULL,
                numerator INTEGER, denominator INTEGER, window_days INTEGER NOT NULL,
                reported_on TEXT NOT NULL, settles_on TEXT
            )""",
        ])
        self.assert_initialization_error(EvidenceErrorCode.INCOMPATIBLE_SCHEMA, "secondary_reports.sqlite")

    def test_incompatible_comparison_primary_key(self):
        self.change_database("ab_tests", [
            "DROP TABLE ab_tests",
            """CREATE TABLE ab_tests (
                comparison_id TEXT NOT NULL, arm_id TEXT NOT NULL, delivery_id TEXT NOT NULL,
                assignment_method TEXT NOT NULL, changed_element TEXT NOT NULL,
                held_fixed TEXT NOT NULL, reported_on TEXT NOT NULL,
                PRIMARY KEY (arm_id, comparison_id, delivery_id)
            )""",
        ])
        self.assert_initialization_error(EvidenceErrorCode.INCOMPATIBLE_SCHEMA, "ab_tests.sqlite")

    def test_harmless_additional_column(self):
        self.change_database("ads", ["ALTER TABLE ads ADD COLUMN optional_note TEXT"])
        with open_evidence(Dataset(self.root)) as reader:
            row, = reader.query("SELECT count(*) AS total FROM main.ads")
            self.assertEqual(row["total"], 221)

    def test_window_functions_order_and_bound_values(self):
        with open_evidence(Dataset(self.root)) as reader:
            rows = reader.query("""
                SELECT ad_id, row_number() OVER (ORDER BY ad_id) AS ordinal
                FROM main.ads ORDER BY ad_id LIMIT ?
            """, (3,))
            self.assertEqual([row["ordinal"] for row in rows], [1, 2, 3])
            self.assertEqual([row["ad_id"] for row in rows], sorted(row["ad_id"] for row in rows))
            value = "client's campaign; SELECT 'literal'"
            row, = reader.query("SELECT :value AS value", {"value": value})
            self.assertEqual(row["value"], value)
            self.assertEqual(reader.query("SELECT ad_id FROM main.ads WHERE ad_id = ?", (value,)), [])

    def test_unsupported_sqlite_feature_error(self):
        class NoWindowFunctions(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                if "row_number()" in sql:
                    return super().execute("SELECT unknown_window_function()")
                return super().execute(sql, parameters)

        with self.track_connections(factory=NoWindowFunctions) as connections:
            self.assert_initialization_error(EvidenceErrorCode.UNSUPPORTED_SQLITE)
        connection, = connections
        self.assert_closed(connection)

    def test_insufficient_attachment_limit(self):
        class LimitedAttachments(sqlite3.Connection):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 6)

        with self.track_connections(factory=LimitedAttachments) as connections:
            self.assert_initialization_error(EvidenceErrorCode.UNSUPPORTED_SQLITE)
        connection, = connections
        self.assert_closed(connection)

    def test_query_errors_and_registration_controls(self):
        with open_evidence(Dataset(self.root)) as reader:
            for statement, parameters in (
                ("SELECT absent_column FROM main.ads", ()),
                ("SELECT ?", ()),
                ("SELECT 1; SELECT 2", ()),
                ("PRAGMA query_only = OFF", ()),
                ("ATTACH DATABASE ? AS another", (":memory:",)),
                ("SELECT * FROM main.sqlite_master", ()),
                ("CREATE TEMP TABLE scratch(value)", ()),
            ):
                with self.subTest(statement=statement):
                    with self.error(EvidenceErrorCode.QUERY_FAILED):
                        reader.query(statement, parameters)
            self.assertEqual(reader.query("SELECT 1 AS value")[0]["value"], 1)
        with self.error(EvidenceErrorCode.UNKNOWN_SOURCE):
            Dataset(self.root).database_file("ads")

    def test_connection_failure_is_explicit(self):
        dataset = Dataset(self.root)
        with patch("agent.evidence.sqlite3.connect", side_effect=sqlite3.OperationalError("cannot open")):
            with self.error(EvidenceErrorCode.CONNECTION_FAILED, "ads.sqlite"):
                with open_evidence(dataset):
                    self.fail("Initialization unexpectedly succeeded")

    def test_owned_paths_resolve_with_special_characters_from_another_cwd(self):
        marker = "#?" if os.name != "nt" else "#%"
        brief = self.root / "campaign_briefs" / f"sample {marker}.md"
        asset = self.root / "media" / f"asset {marker}.mp4"
        brief.write_text("brief contents", encoding="utf-8")
        asset.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        previous = Path.cwd()
        os.chdir(self.scratch)
        self.addCleanup(os.chdir, previous)

        dataset = Dataset(self.root, release_id="fixture")
        self.assertEqual(dataset.brief(f"campaign_briefs/{brief.name}").path, brief)
        source = dataset.media(f"media/{asset.name}")
        self.assertEqual((source.path, source.relative_path, source.release_id),
                         (asset, f"media/{asset.name}", "fixture"))
        self.assertEqual(dataset.request_csv().relative_path, "marketing_requests.csv")
        self.assertEqual(
            dataset.request_csv(sample=True).relative_path, "sample_marketing_requests.csv"
        )
        with open_evidence(dataset) as reader:
            self.assertEqual(reader.query("SELECT count(*) FROM ab_tests.ab_tests")[0][0], 210)

    def test_root_and_required_file_types(self):
        for path in (Path("dataset"), self.root / "missing", self.root / "marketing_requests.csv"):
            with self.subTest(path=path):
                with self.error(EvidenceErrorCode.CONFIGURATION):
                    Dataset(path)
        directory = self.root / "campaign_briefs"
        directory.rmdir()
        directory.write_text("file", encoding="utf-8")
        with self.error(EvidenceErrorCode.INVALID_SOURCE_TYPE, "campaign_briefs"):
            Dataset(self.root)

    def test_inaccessible_source_is_distinct(self):
        real_open = Path.open

        def open_file(path, *args, **kwargs):
            if path.name == "marketing_requests.csv":
                raise PermissionError("fixture denies read")
            return real_open(path, *args, **kwargs)

        with patch.object(Path, "open", open_file):
            with self.error(EvidenceErrorCode.INACCESSIBLE_SOURCE, "marketing_requests.csv"):
                Dataset(self.root)

    def test_path_traversal_and_worked_output_are_rejected(self):
        dataset = Dataset(self.root)
        for method, path in (
            (dataset.media, "media/sub/../../sample_output.csv"),
            (dataset.brief, "campaign_briefs/../sample_output.csv"),
            (dataset.brief, "sample_output.csv"),
            (dataset.media, str(self.scratch / "external.jpg")),
            (dataset.media, "C:\\external.jpg"),
        ):
            with self.subTest(path=path):
                with self.error(EvidenceErrorCode.UNSAFE_PATH):
                    method(path)

    def test_missing_and_wrong_asset_type(self):
        dataset = Dataset(self.root)
        with self.error(EvidenceErrorCode.MISSING_SOURCE, "campaign_briefs/missing.md"):
            dataset.brief("campaign_briefs/missing.md")
        invalid = self.root / "media" / "fake.jpg"
        invalid.write_text("text content", encoding="utf-8")
        with self.error(EvidenceErrorCode.INVALID_SOURCE_TYPE, "media/fake.jpg"):
            dataset.media("media/fake.jpg")
        text = self.root / "media" / "fake.txt"
        text.write_text("text content", encoding="utf-8")
        with self.error(EvidenceErrorCode.INVALID_SOURCE_TYPE, "media/fake.txt"):
            dataset.media("media/fake.txt")
        (self.root / "campaign_briefs" / "directory.md").mkdir()
        with self.error(EvidenceErrorCode.INVALID_SOURCE_TYPE, "campaign_briefs/directory.md"):
            dataset.brief("campaign_briefs/directory.md")

    def test_symlink_escapes_and_worked_answer_aliases(self):
        outside = self.scratch / "outside.jpg"
        outside.write_bytes(b"\xff\xd8\xff")
        outside_link = self.root / "media" / "alias.jpg"
        brief_link = self.root / "campaign_briefs" / "worked.md"
        try:
            outside_link.symlink_to(outside)
            brief_link.symlink_to(self.root / "sample_output.csv")
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"Symlinks unavailable: {error}")
        dataset = Dataset(self.root)
        with self.error(EvidenceErrorCode.UNSAFE_PATH, "media/alias.jpg"):
            dataset.media("media/alias.jpg")
        with self.error(EvidenceErrorCode.UNSAFE_PATH, "campaign_briefs/worked.md"):
            dataset.brief("campaign_briefs/worked.md")
        request = self.root / "marketing_requests.csv"
        request.unlink()
        request.symlink_to(self.root / "sample_output.csv")
        with self.error(EvidenceErrorCode.UNSAFE_PATH, "marketing_requests.csv"):
            Dataset(self.root)
