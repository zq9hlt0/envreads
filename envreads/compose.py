"""Read variables from Docker Compose files, without a YAML library.

Two things make Compose take a variable from the shell or the project's .env:
interpolation in a value ($X, ${X:-default}, ...) and a bare name listed under
"environment" or "args".
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .model import Read

# Longest run of lines one substitution is followed across.
MAX_JOINED = 20

# Set by the shell or the system on the machine running Compose, not project config.
HOST_VARS = frozenset({"HOME", "PATH", "PWD", "SHELL", "USER"})

_FILE = re.compile(r"(?:docker-)?compose(?:\.[^/]+)?\.ya?ml\Z")
_NAME = re.compile(r"[_A-Za-z][_A-Za-z0-9]*")
_KEY = re.compile(r"""(\s*(?:-\s+)*)("(?:[^"\\]|\\.)*"|'[^']*'|[^\s'"#{\[&*!|>%@`-][^#]*?|-[^\s#][^#]*?):(?=\s|\Z)""")
_BLOCK = re.compile(r"(?:^|\s)[|>][-+0-9]*\s*(?:#.*)?\Z")


def is_compose_file(name: str) -> bool:
    return _FILE.match(name.lower()) is not None


def _closing_brace(text: str, start: int) -> int:
    """Index of the brace closing the "${" whose body starts at start, or -1."""
    depth = 1
    i = start
    while i < len(text):
        if text.startswith("$$", i):
            i += 2
            continue
        if text.startswith("${", i):
            depth += 1
            i += 2
            continue
        if text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def interpolations(text: str, fallback: bool = False) -> List[Tuple[str, bool, Optional[str], bool, int]]:
    """(name, required, default, has_default, offset) for each substitution in text.

    fallback is True inside another substitution's default or message, where the
    variable is only needed some of the time.
    """
    found = []
    i = 0
    while True:
        i = text.find("$", i)
        if i < 0:
            return found
        if text.startswith("$$", i):
            i += 2
            continue
        if not text.startswith("${", i):
            m = _NAME.match(text, i + 1)
            if m:
                found.append((m.group(), not fallback, None, False, i))
                i = m.end()
            else:
                i += 1
            continue
        end = _closing_brace(text, i + 2)
        m = _NAME.match(text, i + 2)
        if end < 0 or not m:
            i += 2
            continue
        rest = text[m.end():end]
        op = next((o for o in (":-", ":?", ":+", "-", "?", "+") if rest.startswith(o)), "")
        if rest and not op:  # not a form Compose accepts
            i = end + 1
            continue
        arg = rest[len(op):]
        kind = op[-1:]
        default = arg if kind == "-" and "$" not in arg else None
        required = not fallback and kind in ("", "?")
        found.append((m.group(), required, default, kind == "-", i))
        inner = m.end() + len(op)
        for name, req, dflt, has, offset in interpolations(arg, fallback=True):
            found.append((name, req, dflt, has, inner + offset))
        i = end + 1


def _unclosed(text: str) -> bool:
    text = text.replace("$$", "")
    i = text.rfind("${")
    while i >= 0:
        if _closing_brace(text, i + 2) < 0:
            return True
        i = text.rfind("${", 0, i)
    return False


def _strip_comment(line: str, quote: str) -> Tuple[str, str]:
    """Drop a YAML comment. quote is the quoted scalar still open from the line above."""
    i = 0
    value_start = True  # a quote opens a scalar only where a value can begin
    while i < len(line):
        c = line[i]
        if quote:
            if quote == '"' and c == "\\":
                i += 2
                continue
            if c == quote:
                if quote == "'" and line[i + 1:i + 2] == "'":
                    i += 2
                    continue
                quote = ""
                value_start = False
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i], ""
        elif c in "\"'" and value_start:
            quote = c
        elif c in "[{,":
            value_start = True
        elif c in ":-" and line[i + 1:i + 2] in (" ", "\t", ""):
            value_start = True
        elif c not in " \t":
            value_start = False
        i += 1
    return line, quote


def scan_compose(path: str, text: str) -> List[Read]:
    reads: List[Read] = []
    quote = ""
    block_indent = -1  # indentation of the line that opened a | or > block
    names_indent = -1  # indentation of an open "environment:" or "args:" key

    held = ""  # text holding a "${" that has not closed yet
    held_indent = 0
    starts: List[Tuple[int, int]] = []  # (offset in held, line number)

    def flush() -> None:
        nonlocal held
        for name, required, default, has_default, offset in interpolations(held):
            if name not in HOST_VARS:
                lineno = max(s for s in starts if s[0] <= offset)[1]
                reads.append(Read(name, path, lineno, required, default, has_default))
        held = ""
        starts.clear()

    def add(value: str, lineno: int, indent: int, more: bool) -> None:
        """more: the YAML scalar may continue on the next line."""
        nonlocal held, held_indent
        if held:
            if held.endswith("\\"):  # escaped line break in a double-quoted scalar
                held = held[:-1]
            else:
                held += " "
            value = value.strip()
        else:
            held_indent = indent
        starts.append((len(held), lineno))
        held += value.rstrip()
        if not (more and len(starts) < MAX_JOINED and _unclosed(held)):
            flush()

    for lineno, raw in enumerate(text.splitlines(), 1):
        indent = len(raw) - len(raw.lstrip(" "))
        if block_indent >= 0:
            if not raw.strip() or indent > block_indent:
                add(raw, lineno, block_indent, True)  # "#" is ordinary text in a block
                continue
            block_indent = -1
            flush()
        continued = bool(quote)
        line, quote = _strip_comment(raw, quote)
        if not line.strip():
            continue
        if held and not continued and indent <= held_indent:
            flush()
        key = None if continued or held else _KEY.match(line)
        value = line[key.end():] if key else line

        if names_indent >= 0 and not continued:
            item = line.strip()
            if indent > names_indent or (indent == names_indent and item.startswith("-")):
                if item.startswith("- "):
                    bare = item[2:].strip().strip("\"'")
                elif key and not value.strip():
                    bare = key.group(2).strip("\"'")
                else:
                    bare = ""
                if _NAME.fullmatch(bare) and bare not in HOST_VARS:
                    reads.append(Read(bare, path, lineno, False))
            else:
                names_indent = -1
        if key and key.group(2) in ("environment", "args") and not value.strip():
            names_indent = len(key.group(1))

        add(value, lineno, len(key.group(1)) if key else indent, True)
        if not continued and _BLOCK.search(value):
            block_indent = len(key.group(1)) if key else indent
    flush()
    return reads
