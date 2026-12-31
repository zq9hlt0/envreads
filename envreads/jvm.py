"""Find environment reads in Java, Kotlin and Gradle files."""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .model import Read

JVM_EXT = {".java", ".kt", ".kts", ".gradle"}

_TOKEN = re.compile(r'"""|"|\'|//|/\*|\{|\}')
_CHAR = re.compile(r"'(?:[^'\\\n]|\\[^\n][0-9a-fA-F]{0,4})'")


_GSTRING_ENV = re.compile(r"(?<!\\)\$(System\.env(?:\.[A-Za-z_]\w*)?)")


def _strip(text: str, ext: str) -> str:
    """Blank comments and string contents, keeping offsets and ${...} code."""
    out = list(text)
    kotlin, gradle = ext in (".kt", ".kts"), ext == ".gradle"
    templates = kotlin or gradle

    def blank(a: int, b: int) -> None:
        out[a:b] = [c if c == "\n" else " " for c in out[a:b]]

    # each entry is a brace depth, or the quote of a string that ${ interrupted
    stack: List[str] = []
    i, quote = 0, ""
    while i < len(text):
        if quote:
            start = i
            while i < len(text) and not text.startswith(quote, i):
                if text[i] == "\\" and not (kotlin and quote == '"""'):
                    i += 2
                    continue
                if len(quote) == 1 and text[i] == "\n":
                    break  # an unclosed quote (a slashy regex, say) ends with its line
                if templates and quote[0] == '"' and text.startswith("${", i):
                    break
                i += 1
            blank(start, min(i, len(text)))
            if gradle and quote[0] == '"':  # Groovy also reads "$System.env.X"
                for m in _GSTRING_ENV.finditer(text, start, min(i, len(text))):
                    out[m.start(1):m.end(1)] = m.group(1)
            if text.startswith("${", i) and not text.startswith(quote, i):
                stack.append(quote)
                quote, i = "", i + 2
            else:
                i, quote = i + len(quote), ""
            continue
        m = _TOKEN.search(text, i)
        if not m:
            break
        token, i = m.group(), m.end()
        if token in ('"', '"""'):
            quote = token
        elif token == "'":
            if gradle:
                if text.startswith("'''", m.start()):
                    quote, i = "'''", m.start() + 3
                else:
                    quote = "'"
            else:
                char = _CHAR.match(text, m.start())
                if char:
                    blank(m.start() + 1, char.end() - 1)
                    i = char.end()
        elif token == "//":
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            blank(m.start(), end)
            i = end
        elif token == "/*":
            depth, at = 1, i
            while depth:
                close = text.find("*/", at)
                if close < 0:
                    at = len(text)
                    break
                nested = text.find("/*", at, close) if kotlin else -1
                if nested < 0:
                    depth, at = depth - 1, close + 2
                else:
                    depth, at = depth + 1, nested + 2
            blank(m.start(), at)
            i = at
        elif token == "{":
            stack.append("{")
        elif stack:
            opened = stack.pop()
            if opened != "{":
                quote = opened
    return "".join(out)


_STRING = r"""(?:"(?P<dq>(?:[^"\\\n$]|\\[\\"'])*)"|'(?P<sq>[^'\\\n]*)')"""
_CONSTANT = r"(?P<name>(?:[A-Za-z_]\w*\s*\.\s*)*[A-Z_][A-Z0-9_]*)(?![\w.(])"
_ARGUMENT = re.compile(r"\s*(?:%s|%s)\s*(?=[,)\]])" % (_STRING, _CONSTANT))
_LITERAL = re.compile(r"\s*(?:%s)" % _STRING)
_DECLARED = re.compile(
    r"\b(?:static\s+final\s+String|final\s+static\s+String|const\s+val|static\s+final\s+def)\s+"
    r"(?P<name>[A-Z_][A-Z0-9_]*)(?:\s*:\s*String)?\s*=\s*")
_VALUE = re.compile(r"""(?:"([^"\\\n$]*)"|'([^'\\\n]*)')[ \t]*(?=;|\n|$|//|\})""")
_GETENV = re.compile(r"(?<![\w$.])(?:java\s*\.\s*lang\s*\.\s*)?System\s*\.\s*(?:getenv\b|(?P<env>env\b))")
_STATIC = re.compile(r"\bimport\s+(?:static\s+)?java\.lang\.System\.(?:getenv|\*)")
_BARE = re.compile(r"(?<![\w$.])getenv(?=\s*\()")
_PROVIDER = re.compile(r"\.\s*environmentVariable\s*(?=\()")
_OPEN = re.compile(r"\s*\(")
_EMPTY = re.compile(r"\s*\(\s*\)")
_INDEX = re.compile(r"\s*\[")
_MEMBER = re.compile(r"\s*(?:\?\s*)?\.\s*(getOrDefault|getValue|containsKey|get)\s*(?=\()")
_PROPERTY = re.compile(r"\s*\??\.\s*([A-Za-z_]\w*)\b(?!\s*[({])")
_ELVIS = re.compile(r"\s*\?:")
_THROWS = re.compile(r"\s*(?:throw\b|error\s*\()")
_END = re.compile(r"[ \t]*(?:[),;\]}]|\r?\n(?!\s*[.+])|$)")


def constants(files: Sequence[Tuple[str, str]]) -> Dict[str, Optional[str]]:
    """String constants by name; None where the project gives a name two values."""
    found: Dict[str, Set[str]] = {}
    for path, text in files:
        if "getenv" not in text and "final" not in text and "const" not in text:
            continue
        code = _strip(text, path[path.rfind("."):])
        for m in _DECLARED.finditer(code):
            value = _VALUE.match(text, m.end())
            if value:
                found.setdefault(m.group("name"), set()).add(
                    value.group(1) if value.group(1) is not None else value.group(2))
    return {name: next(iter(v)) if len(v) == 1 else None for name, v in found.items()}


def scan_jvm(path: str, text: str, shared: Optional[Dict[str, Optional[str]]] = None) -> List[Read]:
    if "getenv" not in text and "System.env" not in text and "environmentVariable" not in text:
        return []
    ext = path[path.rfind("."):].lower()
    code = _strip(text, ext)
    local = constants([(path, text)])
    shared = shared or {}
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    reads: List[Read] = []

    def add(at: int, name: Optional[str], required: bool = False, default: Optional[str] = None) -> None:
        reads.append(Read(name, path, bisect_right(starts, at), required, default, default is not None))

    def argument(at: int) -> Tuple[Optional[str], int]:
        """(variable name or None, offset after the argument) for a call opened before `at`."""
        m = _ARGUMENT.match(text, at)
        if not m or not code.startswith(text[m.end():m.end() + 1], m.end()):
            return None, at
        if m.group("name") is None:
            value = m.group("dq") if m.group("dq") is not None else m.group("sq")
            return value, m.end()
        name = re.split(r"\s*\.\s*", m.group("name"))[-1]
        return local.get(name, shared.get(name)), m.end()

    def literal(at: int) -> Optional[str]:
        m = _LITERAL.match(text, at)
        if not m or not _END.match(code, m.end()):
            return None
        return m.group("dq") if m.group("dq") is not None else m.group("sq")

    closes: Dict[int, int] = {}  # opening bracket -> offset past the one closing it
    open_at: List[int] = []
    for bracket in re.finditer(r"[()\[\]]", code):
        if bracket.group() in "([":
            open_at.append(bracket.start())
        elif open_at:
            closes[open_at.pop()] = bracket.end()

    def lookup(start: int, at: int, required: bool = False, second: bool = False) -> None:
        """A name starting at `at`, inside an open bracket."""
        name, end = argument(at)
        default = None
        if second:
            comma = re.compile(r"\s*,").match(code, end)
            default = literal(comma.end()) if comma and name else None
        after = closes.get(at - 1, len(code))
        if ext in (".kt", ".kts", ".gradle"):
            if code.startswith("!!", after):
                required = True
            elvis = _ELVIS.match(code, after)
            if elvis:
                if _THROWS.match(code, elvis.end()):
                    required = True
                else:
                    default = literal(elvis.end())
        add(start, name, required, default)

    calls = list(_GETENV.finditer(code))
    if _STATIC.search(code):
        calls += [m for m in _BARE.finditer(code)
                  if not re.search(r"(?:\bString|\bfun)\s+$", code[max(0, m.start() - 30):m.start()])]
    for m in calls:
        at = m.end()
        if m.groupdict().get("env"):  # Groovy's System.env
            if ext != ".gradle":
                continue
        else:
            opened = _OPEN.match(code, at)
            if not opened:
                continue
            empty = _EMPTY.match(code, at)
            if not empty:
                lookup(m.start(), opened.end())
                continue
            at = empty.end()
        index = _INDEX.match(code, at)
        member = _MEMBER.match(code, at)
        if index and ext != ".java":
            lookup(m.start(), index.end())
        elif member:
            opened = _OPEN.match(code, member.end())
            assert opened
            lookup(m.start(), opened.end(), member.group(1) == "getValue",
                   member.group(1) == "getOrDefault")
        elif ext == ".gradle" and m.groupdict().get("env"):
            prop = _PROPERTY.match(code, at)
            if prop:
                elvis = _ELVIS.match(code, prop.end())
                add(m.start(), prop.group(1), False, literal(elvis.end()) if elvis else None)
    for m in _PROVIDER.finditer(code):
        opened = _OPEN.match(code, m.end())
        assert opened
        name, _ = argument(opened.end())
        add(m.start(), name)
    return sorted(reads, key=lambda r: r.line)
