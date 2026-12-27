"""Turn "read but documented nowhere" into lines for the example dotenv file."""

from __future__ import annotations

import os
import re
from typing import List, Optional, Sequence, Tuple

from .compose import HOST_VARS
from .docs import _ASSIGN, _unquote, is_dotenv_doc
from .model import Read, Report

# Provided by the system or the CI runner. A project should not set these in a
# dotenv file, and an empty entry copied into .env would override the real one.
AMBIENT = HOST_VARS | {"CI", "HOSTNAME", "LANG", "LOGNAME", "TERM", "TMPDIR"}
NEW_FILE = ".env.example"
# unquoted text with nothing a loader would interpret
_PLAIN = re.compile(r"[^\"'`$\\]*")


class WriteError(ValueError):
    pass


def target_file(root: str, name: Optional[str] = None) -> str:
    """The dotenv example to add to, as a path relative to root."""
    if not os.path.isdir(root):
        raise WriteError("needs a project directory, not a single file")
    if name is None:
        found = sorted(n for n in os.listdir(root) if is_dotenv_doc(n))
        if len(found) > 1:
            raise WriteError("several example files (%s); pick one with --to" % ", ".join(found))
        name = found[0] if found else NEW_FILE
    if not is_dotenv_doc(os.path.basename(name)):
        raise WriteError("%s is not an example dotenv file (such as %s); real .env files are never written"
                         % (name, NEW_FILE))
    path = os.path.join(root, name)
    if os.path.islink(path):
        raise WriteError("%s is a symlink; not writing through it" % name)
    inside = os.path.join(os.path.realpath(root), "")
    if not os.path.realpath(path).startswith(inside):
        raise WriteError("%s is outside the project directory" % name)
    return name


def _encode(value: str) -> Optional[str]:
    """value as dotenv text that loaders read back unchanged, or None.

    Loaders disagree about quotes, backslashes and "$", so only forms that
    Docker Compose and python-dotenv both take literally are used.
    """
    if not value.isprintable():
        return None
    if not value or (_PLAIN.fullmatch(value) and not value.startswith(("#", " "))
                     and not value.endswith(" ") and " #" not in value):
        text = value
    elif not set(value) & set('"\\$'):
        text = '"%s"' % value
    elif not set(value) & set("'\\") and "${" not in value:
        text = "'%s'" % value
    else:
        return None
    return text if _unquote(text) == value else None


def _entry(name: str, reads: Sequence[Read]) -> List[str]:
    first = reads[0]
    # a file name may hold a newline, which would end the comment
    path = "".join(c if c.isprintable() else repr(c)[1:-1] for c in first.path)
    where = "%s:%d" % (path, first.line)
    more = len({(r.path, r.line) for r in reads}) - 1
    if more:
        where += " and %d more" % more
    defaults = sorted({r.default for r in reads if r.default is not None})
    if any(r.required for r in reads):
        return ["# required, read at " + where, name + "="]
    lines = ["# optional, read at " + where]
    value = ""
    if len(defaults) == 1:
        encoded = _encode(defaults[0])
        if encoded is None:
            lines.append("# the code default cannot be written safely here; see the code")
        else:
            value = encoded
    elif defaults:
        lines.append("# the code uses different defaults: " + ", ".join(repr(d) for d in defaults))
    return lines + ["# %s=%s" % (name, value)]


def suggest(report: Report) -> Tuple[str, List[str], List[str]]:
    """(text to append, names it adds, names left for the reader to judge)."""
    missing = [f.name for f in report.findings if f.kind == "undocumented"]
    blocks, added, skipped = [], [], []
    for name in sorted(missing):
        reads = [r for r in report.reads if r.name == name]
        lines = _entry(name, reads)
        match = _ASSIGN.match(lines[-1])
        # lowercase names are not recognised when commented out
        if name in AMBIENT or not match or match.group(2) != name or (
                lines[-1].startswith("#") and not re.fullmatch(r"[A-Z][A-Z0-9_]*", name)):
            skipped.append(name)
            continue
        blocks.append("\n".join(lines) + "\n")
        added.append(name)
    return "\n".join(blocks), added, skipped


def append(root: str, name: str, block: str) -> None:
    """Add the block at the end; existing bytes are left as they are."""
    path = os.path.join(root, name)
    try:
        with open(path, "rb") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = b""
    newline = b"\r\n" if b"\r\n" in old else b"\n"
    gap = b""
    if old:
        gap = newline if old.endswith(b"\n") else newline * 2
    with open(path, "ab") as fh:
        fh.write(gap + block.encode("utf-8", errors="replace").replace(b"\n", newline))
