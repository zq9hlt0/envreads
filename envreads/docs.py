"""Find environment variables named in documenting files."""

from __future__ import annotations

import fnmatch
import os
import re
from typing import List, Optional, Sequence, Tuple

from .model import Doc
from .scan import DEFAULT_EXCLUDES, _read_text, subdirs

DOTENV_PATTERNS = (
    ".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults",
    "env.example", "env.sample", "example.env", "sample.env", "*.env.example", "*.env.sample",
)

# Variants such as .env.example.complete or .env.testing.example hold other
# settings on purpose, so they only count as naming a variable.
VARIANT_PATTERNS = (
    ".env.*.example", ".env.*.sample", ".env.*.template", ".env.*.dist",
    ".env.example.*", ".env.sample.*", ".env.template.*",
)
_BACKUPS = (".bak", ".backup", ".old", ".orig", ".rej", ".swp", "~")

_ASSIGN = re.compile(r"^\s*(#\s*)?(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
_MD_TICK = re.compile(r"`([A-Z][A-Z0-9_]{2,})(?:=([^`]*))?`")
_MD_ASSIGN = re.compile(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]{2,})=(\S.*?)?\s*$")


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    # strip a trailing inline comment on unquoted values
    return re.split(r"\s+#", v, maxsplit=1)[0].strip()


def is_dotenv_doc(name: str) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in DOTENV_PATTERNS)


def is_variant_doc(name: str) -> bool:
    if is_dotenv_doc(name) or name.endswith(_BACKUPS):
        return False
    return any(fnmatch.fnmatch(name, p) for p in VARIANT_PATTERNS)


def is_markdown_doc(rel: str) -> bool:
    base = os.path.basename(rel).lower()
    return base.endswith((".md", ".markdown", ".rst")) and (
        base.startswith("readme") or "/docs/" in "/" + rel.lower() or base.startswith(("config", "install", "deploy", "env"))
    )


def parse_dotenv(rel: str, text: str) -> List[Doc]:
    docs: List[Doc] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        m = _ASSIGN.match(line)
        if not m:
            continue
        commented = bool(m.group(1))
        name = m.group(2)
        if commented and not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            continue  # prose such as "# note=..." is not a variable
        value = m.group(3)
        if value.startswith("#") and line[: m.start(3)].endswith((" ", "\t")):
            value = ""  # "NAME= # note" has no value
        docs.append(Doc(name, rel, lineno, _unquote(value), commented))
    return docs


def parse_markdown(rel: str, text: str) -> List[Doc]:
    docs: List[Doc] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for m in _MD_TICK.finditer(line):
            docs.append(Doc(m.group(1), rel, lineno, _unquote(m.group(2)) if m.group(2) else None))
        m2 = _MD_ASSIGN.match(line)
        if m2:
            docs.append(Doc(m2.group(1), rel, lineno, _unquote(m2.group(2) or "")))
    return docs


def scan_docs(root: str, excludes: Sequence[str] = DEFAULT_EXCLUDES) -> Tuple[List[Doc], List[str]]:
    base = os.path.abspath(root)
    docs: List[Doc] = []
    files: List[str] = []
    excl = set(excludes)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = subdirs(dirpath, dirnames, excl)
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, base).replace(os.sep, "/")
            if is_dotenv_doc(name) or is_variant_doc(name):
                docs.extend(parse_dotenv(rel, _read_text(path)))
                files.append(rel)
            elif is_markdown_doc(rel):
                docs.extend(parse_markdown(rel, _read_text(path)))
                files.append(rel)
    return docs, files
