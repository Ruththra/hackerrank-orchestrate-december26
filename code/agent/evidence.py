"""Run-scoped access to the registered release sources.

Query text belongs to Python retrieval modules. Model-facing tools should accept
typed lookup arguments and bind them to queries owned by those modules.
"""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
import sqlite3
import stat


def release_identity(dataset: "Dataset", *, sample: bool) -> str:
    """Fingerprint the run's tabular release sources for trace replay."""
    sources = [*(dataset.database_file(database) for database in Database), *dataset.brief_files(),
               dataset.request_csv(sample=sample)]
    digest = sha256()
    for source in sorted(sources, key=lambda item: item.relative_path):
        with source.path.open("rb") as stream:
            digest.update(source.relative_path.encode() + b"\0" + file_digest(stream, "sha256").digest())
    return "sha256:" + digest.hexdigest()


class EvidenceErrorCode(StrEnum):
    CONFIGURATION = "configuration"
    MISSING_SOURCE = "missing_source"
    INACCESSIBLE_SOURCE = "inaccessible_source"
    INVALID_SOURCE_TYPE = "invalid_source_type"
    UNSAFE_PATH = "unsafe_path"
    UNKNOWN_SOURCE = "unknown_source"
    INVALID_DATABASE = "invalid_database"
    MISSING_TABLE = "missing_table"
    MISSING_COLUMN = "missing_column"
    INCOMPATIBLE_SCHEMA = "incompatible_schema"
    UNSUPPORTED_SQLITE = "unsupported_sqlite"
    CONNECTION_FAILED = "connection_failed"
    QUERY_FAILED = "query_failed"
    INVALID_REQUEST = "invalid_request"
    INVALID_BRIEF = "invalid_brief"
    DUPLICATE_CASE = "duplicate_case"
    DUPLICATE_CAMPAIGN = "duplicate_campaign"
    UNKNOWN_CASE = "unknown_case"
    UNKNOWN_CAMPAIGN = "unknown_campaign"
    INVALID_CASE_CONTEXT = "invalid_case_context"
    RELATIONAL_INTEGRITY = "relational_integrity"


class EvidenceError(Exception):
    """A failed operation with a stable code and optional dataset-relative source."""

    def __init__(
        self, code: EvidenceErrorCode, message: str, *, source: str | None = None
    ) -> None:
        self.code = code
        self.source = source
        super().__init__(f"{source}: {message}" if source else message)


class Database(StrEnum):
    ADS = "ads"
    CASE_SCOPES = "case_scopes"
    DELIVERY_REPORT = "delivery_report"
    OUTCOME_REPORTS = "outcome_reports"
    SECONDARY_REPORTS = "secondary_reports"
    AD_LIMITS = "ad_limits"
    AB_TESTS = "ab_tests"
    VIDEO_SEGMENT_METRICS = "video_segment_metrics"

    @property
    def table(self) -> str:
        return self.value

    @property
    def alias(self) -> str:
        return "main" if self is Database.ADS else self.value


@dataclass(frozen=True)
class SourceFile:
    path: Path
    relative_path: str
    release_id: str | None
    database: Database | None = None


@dataclass(frozen=True)
class Dataset:
    root: Path
    release_id: str | None = None

    def __post_init__(self) -> None:
        try:
            root = Path(self.root)
            if not root.is_absolute():
                raise EvidenceError(
                    EvidenceErrorCode.CONFIGURATION, "Dataset root must be an absolute path"
                )
            root = root.resolve(strict=True)
            if not root.is_dir():
                raise EvidenceError(
                    EvidenceErrorCode.CONFIGURATION, "Dataset root must be a directory"
                )
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            raise EvidenceError(
                EvidenceErrorCode.CONFIGURATION, "Dataset root could not be resolved"
            ) from error
        object.__setattr__(self, "root", root)
        for database in Database:
            self.database_file(database)
        self.request_csv()
        self.request_csv(sample=True)
        for directory in ("campaign_briefs", "media"):
            self._resolve(PurePosixPath(directory), directory=True, fixed=True)

    def database_file(self, database: Database) -> SourceFile:
        if not isinstance(database, Database):
            raise EvidenceError(EvidenceErrorCode.UNKNOWN_SOURCE, "Unregistered database")
        relative = PurePosixPath(f"{database.value}.sqlite")
        return self._registered_file(relative, database)

    def request_csv(self, *, sample: bool = False) -> SourceFile:
        name = "sample_marketing_requests.csv" if sample else "marketing_requests.csv"
        return self._registered_file(PurePosixPath(name))

    def brief(self, relative_path: str) -> SourceFile:
        return self._asset(relative_path, "campaign_briefs", {".md"})

    def brief_files(self) -> tuple[SourceFile, ...]:
        relative = PurePosixPath("campaign_briefs")
        directory = self._resolve(relative, directory=True, fixed=True)
        try:
            names = sorted(path.name for path in directory.iterdir() if path.suffix.lower() == ".md")
        except OSError as error:
            raise _source_error(error, relative.as_posix()) from error
        return tuple(self.brief((relative / name).as_posix()) for name in names)

    def media(self, relative_path: str) -> SourceFile:
        source = self._asset(relative_path, "media", {".jpg", ".jpeg", ".mp4"})
        header = _read_prefix(source, 12)
        is_video = PurePosixPath(source.relative_path).suffix.lower() == ".mp4"
        if is_video != (source.path.suffix.lower() == ".mp4"):
            valid = False
        elif is_video:
            valid = len(header) == 12 and header[4:8] == b"ftyp"
        else:
            valid = header.startswith(b"\xff\xd8\xff")
        if not valid:
            raise EvidenceError(
                EvidenceErrorCode.INVALID_SOURCE_TYPE,
                "File signature does not match the registered media type",
                source=source.relative_path,
            )
        return source

    def _asset(self, value: str, directory: str, extensions: set[str]) -> SourceFile:
        if not isinstance(value, str):
            raise EvidenceError(EvidenceErrorCode.UNSAFE_PATH, "Expected a dataset-relative string")
        relative = PurePosixPath(value)
        if (
            len(relative.parts) < 2
            or relative.parts[0] != directory
            or ".." in relative.parts
            or "\\" in value
            or "\x00" in value
        ):
            raise EvidenceError(
                EvidenceErrorCode.UNSAFE_PATH, f"Expected a relative file under {directory}/"
            )
        path = self._resolve(relative)
        if relative.suffix.lower() not in extensions or path.suffix.lower() not in extensions:
            raise EvidenceError(
                EvidenceErrorCode.INVALID_SOURCE_TYPE,
                "Unsupported file extension",
                source=relative.as_posix(),
            )
        return SourceFile(path, relative.as_posix(), self.release_id)

    def _registered_file(self, relative: PurePosixPath, database: Database | None = None) -> SourceFile:
        path = self._resolve(relative, fixed=True)
        return SourceFile(path, relative.as_posix(), self.release_id, database)

    def _resolve(
        self, relative: PurePosixPath, *, directory: bool = False, fixed: bool = False
    ) -> Path:
        source = relative.as_posix()
        candidate = self.root.joinpath(*relative.parts)
        # Resolve even a missing target to detect a dangling link out of scope.
        try:
            resolved = candidate.resolve()
        except (RuntimeError, ValueError) as error:
            raise EvidenceError(
                EvidenceErrorCode.UNSAFE_PATH, "Path could not be resolved safely", source=source
            ) from error
        except OSError as error:
            raise _source_error(error, source) from error

        allowed = self.root if fixed else self.root / relative.parts[0]
        if not resolved.is_relative_to(allowed) or (fixed and resolved != candidate):
            raise EvidenceError(
                EvidenceErrorCode.UNSAFE_PATH,
                "Path does not resolve to its registered source or directory",
                source=source,
            )

        try:
            mode = resolved.stat().st_mode
            expected_type = stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)
            if not expected_type:
                raise EvidenceError(
                    EvidenceErrorCode.INVALID_SOURCE_TYPE,
                    "Expected a directory" if directory else "Expected a regular file",
                    source=source,
                )
            if directory:
                next(resolved.iterdir(), None)
            else:
                with resolved.open("rb"):
                    pass
        except OSError as error:
            raise _source_error(error, source) from error
        return resolved


def _source_error(error: OSError, source: str) -> EvidenceError:
    if isinstance(error, (FileNotFoundError, NotADirectoryError)):
        return EvidenceError(EvidenceErrorCode.MISSING_SOURCE, "Source was not found", source=source)
    return EvidenceError(
        EvidenceErrorCode.INACCESSIBLE_SOURCE, "Source could not be opened", source=source
    )


def _read_prefix(source: SourceFile, length: int) -> bytes:
    try:
        with source.path.open("rb") as handle:
            return handle.read(length)
    except OSError as error:
        raise _source_error(error, source.relative_path) from error


# Declared types and key structure from the verified Phase 02 release schema.
@dataclass(frozen=True)
class _Schema:
    text: str
    required: str
    primary_key: tuple[str, ...]
    integers: str = ""
    reals: str = ""
    unique: tuple[str, ...] = ()


_SCHEMAS = {
    Database.ADS: _Schema(
        "ad_id campaign_id ad_copy cta media_path ad_source brand",
        "ad_id campaign_id media_path ad_source brand",
        ("ad_id",),
    ),
    Database.CASE_SCOPES: _Schema(
        "scope_id case_id country region audience platform channel device os language age_band",
        "scope_id country audience platform channel",
        ("scope_id",),
        integers="eligible",
        reals="max_spend_usd",
    ),
    Database.DELIVERY_REPORT: _Schema(
        "delivery_id scope_id delivery_date ad_id",
        "delivery_id scope_id delivery_date impressions clicks spend_usd ad_id",
        ("delivery_id",),
        integers="impressions clicks interactions video_starts",
        reals="spend_usd",
    ),
    Database.OUTCOME_REPORTS: _Schema(
        "report_id delivery_id event stage reported_on settles_on measurement_definition",
        "report_id delivery_id event stage reported_on",
        ("report_id",),
        integers="count",
        unique=("delivery_id", "event", "reported_on"),
    ),
    Database.SECONDARY_REPORTS: _Schema(
        "report_id delivery_id metric reported_on settles_on",
        "report_id delivery_id metric window_days reported_on",
        ("report_id",),
        integers="numerator denominator window_days",
        unique=("delivery_id", "metric", "reported_on"),
    ),
    Database.AD_LIMITS: _Schema(
        "limit_id scope_id ad_id effective_on reported_on reason",
        "limit_id scope_id ad_id effective_on reported_on reason",
        ("limit_id",),
        integers="remaining_capacity",
        reals="max_spend_usd",
    ),
    Database.AB_TESTS: _Schema(
        "comparison_id arm_id delivery_id assignment_method changed_element held_fixed reported_on",
        "comparison_id arm_id delivery_id assignment_method changed_element held_fixed reported_on",
        ("comparison_id", "arm_id", "delivery_id"),
    ),
    Database.VIDEO_SEGMENT_METRICS: _Schema(
        "segment_report_id delivery_id reported_on",
        "segment_report_id delivery_id segment_start_ms segment_end_ms "
        "playbacks_at_start playbacks_at_end reported_on",
        ("segment_report_id",),
        integers="segment_start_ms segment_end_ms playbacks_at_start playbacks_at_end cta_clicks",
    ),
}


def _validate_schema(connection: sqlite3.Connection, database: Database) -> None:
    alias, table = database.alias, database.table
    source = f"{database.value}.sqlite"
    # Identifiers come solely from Database. Metadata lookup values are bound.
    entry = connection.execute(
        f'SELECT type, sql FROM "{alias}".sqlite_master WHERE name = ?', (table,)
    ).fetchone()
    if entry is None:
        raise EvidenceError(EvidenceErrorCode.MISSING_TABLE, f"Missing table {table}", source=source)
    if entry["type"] != "table" or entry["sql"].upper().startswith("CREATE VIRTUAL TABLE"):
        raise EvidenceError(
            EvidenceErrorCode.INCOMPATIBLE_SCHEMA, f"{table} must be a regular table", source=source
        )

    schema = _SCHEMAS[database]
    columns = {
        row["name"]: row
        for row in connection.execute("SELECT * FROM pragma_table_xinfo(?, ?)", (table, alias))
    }
    for names, declared_type in (
        (schema.text, "TEXT"), (schema.integers, "INTEGER"), (schema.reals, "REAL")
    ):
        for name in names.split():
            column = columns.get(name)
            if column is None:
                raise EvidenceError(
                    EvidenceErrorCode.MISSING_COLUMN, f"Missing column {table}.{name}", source=source
                )
            if column["type"].upper() != declared_type or column["hidden"]:
                raise EvidenceError(
                    EvidenceErrorCode.INCOMPATIBLE_SCHEMA,
                    f"{table}.{name} must be a stored {declared_type} column",
                    source=source,
                )
    for name in schema.required.split():
        if not columns[name]["notnull"]:
            raise EvidenceError(
                EvidenceErrorCode.INCOMPATIBLE_SCHEMA,
                f"{table}.{name} must be declared NOT NULL",
                source=source,
            )
    primary_key = tuple(
        row["name"]
        for row in sorted(columns.values(), key=lambda row: row["pk"])
        if row["pk"]
    )
    if primary_key != schema.primary_key:
        raise EvidenceError(
            EvidenceErrorCode.INCOMPATIBLE_SCHEMA,
            f"{table} must have primary key {schema.primary_key}",
            source=source,
        )
    if schema.unique and not _has_unique_key(connection, database, schema.unique):
        raise EvidenceError(
            EvidenceErrorCode.INCOMPATIBLE_SCHEMA,
            f"{table} must have unique key {schema.unique}",
            source=source,
        )


def _has_unique_key(
    connection: sqlite3.Connection, database: Database, key: tuple[str, ...]
) -> bool:
    for (index,) in connection.execute(
        'SELECT name FROM pragma_index_list(?, ?) WHERE "unique" AND NOT partial',
        (database.table, database.alias),
    ):
        columns = connection.execute(
            "SELECT name FROM pragma_index_info(?, ?) ORDER BY seqno", (index, database.alias)
        )
        if tuple(name for (name,) in columns) == key:
            return True
    return False


def _database_uri(source: SourceFile) -> str:
    if _read_prefix(source, 16) != b"SQLite format 3\x00":
        raise EvidenceError(
            EvidenceErrorCode.INVALID_DATABASE, "File has no SQLite header", source=source.relative_path
        )
    return source.path.as_uri() + "?mode=ro"


def _startup_error(error: sqlite3.Error, source: str | None) -> EvidenceError:
    primary_code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if primary_code in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
        return EvidenceError(EvidenceErrorCode.INVALID_DATABASE, str(error), source=source)
    return EvidenceError(EvidenceErrorCode.CONNECTION_FAILED, str(error), source=source)


def _check_sqlite(connection: sqlite3.Connection) -> None:
    if connection.getlimit(sqlite3.SQLITE_LIMIT_ATTACHED) < len(Database) - 1:
        raise EvidenceError(
            EvidenceErrorCode.UNSUPPORTED_SQLITE,
            "SQLite cannot attach all seven registered sources",
        )
    try:
        number = connection.execute("SELECT row_number() OVER (ORDER BY 1)").fetchone()[0]
        # Later metadata queries depend on the table-valued PRAGMA interfaces.
        connection.execute("SELECT hidden FROM pragma_table_xinfo(?, ?)", ("ads", "main")).fetchall()
        if number == 1:
            return
    except sqlite3.Error as error:
        failure = _startup_error(error, "ads.sqlite")
        if failure.code == EvidenceErrorCode.INVALID_DATABASE:
            raise failure from error
        if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_ERROR:
            raise failure from error
        raise EvidenceError(
            EvidenceErrorCode.UNSUPPORTED_SQLITE,
            "SQLite must support window functions and schema metadata queries",
        ) from error
    raise EvidenceError(EvidenceErrorCode.UNSUPPORTED_SQLITE, "Unexpected window probe result")


_ALLOWED_TABLES = frozenset((database.alias, database.table) for database in Database)


def _authorize_read(
    action: int, first: str | None, second: str | None, schema: str | None, origin: str | None
) -> int:
    if action == sqlite3.SQLITE_READ and (schema, first) in _ALLOWED_TABLES:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and second != "load_extension":
        return sqlite3.SQLITE_OK
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class EvidenceReader:
    """Structured reads on a connection owned by the open_evidence context."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def query(
        self, sql: str, parameters: Sequence[object] | Mapping[str, object] = ()
    ) -> list[sqlite3.Row]:
        """Execute one trusted SELECT. Specify ORDER BY whenever row order matters."""
        try:
            with closing(self._connection.execute(sql, parameters)) as cursor:
                return cursor.fetchall()
        except (sqlite3.Error, TypeError, ValueError, OverflowError) as error:
            raise EvidenceError(EvidenceErrorCode.QUERY_FAILED, str(error)) from error


@contextmanager
def open_evidence(dataset: Dataset) -> Iterator[EvidenceReader]:
    """Validate and open each source once, then close the run's connection on exit."""
    sources = {database: dataset.database_file(database) for database in Database}
    main = sources[Database.ADS]
    try:
        connection = sqlite3.connect(_database_uri(main), uri=True)
    except sqlite3.Error as error:
        raise _startup_error(error, main.relative_path) from error

    with closing(connection):
        connection.row_factory = sqlite3.Row
        _check_sqlite(connection)
        for database, source in sources.items():
            try:
                alias = database.alias
                if database is not Database.ADS:
                    connection.execute(f'ATTACH DATABASE ? AS "{alias}"', (_database_uri(source),))
                result = connection.execute(f'PRAGMA "{alias}".quick_check(1)').fetchone()
                if result is None or result[0] != "ok":
                    detail = result[0] if result else "no result"
                    raise EvidenceError(
                        EvidenceErrorCode.INVALID_DATABASE,
                        f"SQLite quick_check failed ({detail})",
                        source=source.relative_path,
                    )
                _validate_schema(connection, database)
            except sqlite3.Error as error:
                raise _startup_error(error, source.relative_path) from error

        try:
            connection.execute("PRAGMA query_only = ON")
            if connection.execute("PRAGMA query_only").fetchone()[0] != 1:
                raise EvidenceError(EvidenceErrorCode.UNSUPPORTED_SQLITE, "SQLite query_only is unavailable")
            connection.set_authorizer(_authorize_read)
        except sqlite3.Error as error:
            raise _startup_error(error, None) from error
        yield EvidenceReader(connection)
