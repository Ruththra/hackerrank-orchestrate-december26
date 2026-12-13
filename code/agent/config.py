"""Read project configuration without executing it or changing process state."""

from collections.abc import Mapping
import os
from pathlib import Path
import re
import stat

_PROJECT_ENV = Path(__file__).resolve().parents[2] / ".env"
_ASSIGNMENT = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")
_MAX_CONFIG_BYTES = 64 * 1024


def load_environment(process: Mapping[str, str] = os.environ, *, path: Path = _PROJECT_ENV) -> dict[str, str]:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    try:
        if not no_follow and path.is_symlink():
            raise OSError
        fd = os.open(path, os.O_RDONLY | no_follow | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return dict(process)
    except OSError:
        raise ValueError("Cannot open project environment configuration") from None
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("Project environment configuration must be a regular file")
        raw = source.read(_MAX_CONFIG_BYTES + 1)
    try:
        if len(raw) > _MAX_CONFIG_BYTES or b"\0" in raw:
            raise ValueError
        lines = raw.decode("utf-8-sig").splitlines()
    except ValueError:
        raise ValueError("Invalid project environment configuration") from None

    values = {}
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = _ASSIGNMENT.fullmatch(line)
        if not match:
            raise ValueError(f"Invalid project environment assignment on line {number}")
        key, value = match.groups()
        if value.startswith(('"', "'")):
            literal = re.fullmatch(r"""(?:"([^"]*)"|'([^']*)')(?:\s+#.*)?""", value)
            if not literal:
                raise ValueError(f"Invalid project environment value on line {number}")
            value = next(part for part in literal.groups() if part is not None)
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
            if value.startswith("#"):
                value = ""
            if any(character.isspace() or character in "\"'" for character in value):
                raise ValueError(f"Invalid project environment value on line {number}")
        if key in values:
            raise ValueError(f"Duplicate project environment assignment on line {number}")
        values[key] = value
    return {**values, **process}
