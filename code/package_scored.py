"""Package revalidated scored artifacts at the official submission paths."""

from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from verify_scored import check_credentials, main as verify


def main():
    root = Path.cwd()
    output, evaluation, archive = root / "output.csv", root / "evaluation", root / "code.zip"
    if archive.exists() or not output.is_file():
        raise SystemExit("A generated output.csv and a fresh code.zip destination are required")
    verify(["--dataset-root", "dataset"])
    code = root / "code"
    readme = root / "docs" / "scored-execution" / "reproduction.md"
    paths = {
        "README.md": readme,
        "requirements.txt": root / "requirements.txt",
        ".env.example": root / ".env.example",
        **{p.relative_to(root).as_posix(): p for p in code.glob("*.py")},
        **{p.relative_to(root).as_posix(): p for directory in ("agent", "prompts", "sql")
           for p in (code / directory).iterdir() if p.is_file() and p.suffix in (".py", ".json", ".md", ".sql")},
        **{p.relative_to(root).as_posix(): p for p in (code / "evaluation").glob("*.py")
           if not p.name.startswith("stage")},
        **{p.relative_to(root).as_posix(): p for p in evaluation.iterdir()
           if p.name in ("evaluation.md", "usage_report.md", "scored_traces.jsonl", "superseded_traces.jsonl",
                         "independent_findings.jsonl")},
    }
    check_credentials(paths.values())
    with TemporaryDirectory(dir=root, prefix=".scored-package-") as temp:
        staged = Path(temp) / "code.zip"
        with ZipFile(staged, "x", ZIP_DEFLATED, compresslevel=7) as zipped:
            for name, source in sorted(paths.items()):
                zipped.write(source, name)
        with ZipFile(staged) as zipped:
            if set(zipped.namelist()) != set(paths) or zipped.testzip() is not None:
                raise ValueError("Archive membership or integrity verification failed")
        if staged.stat().st_size > 52_428_800:
            raise ValueError("Code archive exceeds the confirmed 50 MiB limit")
        staged.rename(archive)
    print(f"Verified code.zip with {len(paths)} approved files and {archive.stat().st_size} bytes")


if __name__ == "__main__":
    main()
