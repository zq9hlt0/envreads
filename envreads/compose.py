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

_FILE = re.compile(r"(?:docker-)?compose(?:[._-][^/]*)?\.ya?ml\Z")
_NAME = re.compile(r"[_A-Za-z][_A-Za-z0-9]*")
_KEY = re.compile(r"""(\s*(?:-\s+)*)("(?:[^"\\]|\\.)*"|'[^']*'|[^\s'"#{\[&*!|>%@`-][^#]*?|-[^\s#][^#]*?):(?=\s|\Z)""")
_PROPERTIES = re.compile(r"\s*(?:[&!]\S*(?:\s+|\Z))*")  # anchors and tags
_NULLS = ("", "~", "null", "Null", "NULL")
# one entry of a flow list or mapping that takes its value from the shell
_FLOW_LIST_NAME = re.compile(r"""\s*(["']?)([_A-Za-z][_A-Za-z0-9]*)\1\s*\Z""")
_FLOW_MAP_NAME = re.compile(r"""\s*(["']?)([_A-Za-z][_A-Za-z0-9]*)\1\s*(?::\s*(?:~|null|Null|NULL)?\s*)?\Z""")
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


class _Flow:
    """A [..] or {..} value of "environment" or "args", possibly over several lines."""

    def __init__(self, opening: str) -> None:
        self.pattern = _FLOW_LIST_NAME if opening == "[" else _FLOW_MAP_NAME
        self.depth = 0
        self.quote = ""
        self.item = ""
        self.lineno = 0
        self.done = False

    def feed(self, text: str, lineno: int) -> List[Tuple[str, int]]:
        """Bare names completed by this line, with the line each one is on."""
        names: List[Tuple[str, int]] = []

        def end_item() -> None:
            m = self.pattern.match(self.item)
            if m:
                names.append((m.group(2), self.lineno))
            self.item = ""

        for c in text + " ":
            if self.quote:
                if c == self.quote:
                    self.quote = ""
            elif c in "\"'":
                self.quote = c
            elif c in "[{":
                self.depth += 1
                if self.depth == 1:
                    continue
            elif c in "]}":
                self.depth -= 1
                if self.depth == 0:
                    end_item()
                    self.done = True
                    break
            elif c == "," and self.depth == 1:
                end_item()
                continue
            if not self.item.strip():
                self.lineno = lineno
            self.item += c
        return names


def scan_compose(path: str, text: str) -> List[Read]:
    reads: List[Read] = []
    quote = ""
    block_indent = -1  # indentation of the line that opened a | or > block
    names_indent = -1  # indentation of an open "environment:" or "args:" key

    flow: Optional[_Flow] = None
    held = ""  # text holding a "${" that has not closed yet
    held_indent = 0
    starts: List[Tuple[int, int]] = []  # (offset in held, line number)

    def add_bare(name: str, lineno: int) -> None:
        if name not in HOST_VARS:
            reads.append(Read(name, path, lineno, False))

    def feed_flow(text: str, lineno: int) -> None:
        nonlocal flow
        for name, at in flow.feed(text, lineno):
            add_bare(name, at)
        if flow.done:
            flow = None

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

        name = key.group(2).strip("\"'") if key else ""
        rest = value[_PROPERTIES.match(value).end():].strip()
        if flow:
            feed_flow(line, lineno)
        elif names_indent >= 0 and not continued:
            item = line.strip()
            if indent > names_indent and item[:1] in ("[", "{"):
                flow = _Flow(item[0])
                names_indent = -1
                feed_flow(item, lineno)
            elif indent > names_indent or (indent == names_indent and item.startswith("-")):
                bare = ""
                if item.startswith("- "):
                    bare = item[2:].strip().strip("\"'")
                elif key and rest in _NULLS:
                    bare = name
                if _NAME.fullmatch(bare):
                    add_bare(bare, lineno)
            else:
                names_indent = -1
        if name in ("environment", "args") and not flow:
            if not rest:
                names_indent = len(key.group(1))
            elif rest[0] in "[{":
                flow = _Flow(rest[0])
                feed_flow(rest, lineno)

        add(value, lineno, len(key.group(1)) if key else indent, True)
        if not continued and _BLOCK.search(value):
            block_indent = len(key.group(1)) if key else indent
    flush()
    return reads
