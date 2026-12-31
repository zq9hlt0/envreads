"""Find environment reads in C# files."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from bisect import bisect_right
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .model import Read

CS_EXT = {".cs", ".csx"}

_TOKEN = re.compile(r'//|/\*|(?P<string>(?:(?<!\$)\$+@?|@\$*)?"+)|\'(?:[^\'\\\n]|\\[^\n][0-9a-fA-F]{0,7})\'|\{+|\}+')


def _strip(text: str) -> str:
    """Blank comments and string contents, keeping offsets and the code in holes."""
    out = list(text)

    def blank(a: int, b: int) -> None:
        out[a:b] = [c if c == "\n" else " " for c in out[a:b]]

    # The string a hole interrupted: (quotes, dollars, verbatim), or None for "{"
    stack: List[Optional[Tuple[int, int, bool]]] = []
    string: Optional[Tuple[int, int, bool]] = None
    i = 0
    while i < len(text):
        if string:
            quotes, dollars, verbatim = string
            start = i
            hole = 0  # braces that opened a hole
            while i < len(text):
                c = text[i]
                if c == "\\" and quotes == 1 and not verbatim:
                    i += 2
                elif c == '"':
                    j = i + 1
                    while j < len(text) and text[j] == '"':
                        j += 1
                    if verbatim and (j - i) % 2 == 0:
                        i = j  # "" stands for one quote
                    elif verbatim or j - i >= quotes:
                        break
                    else:
                        i = j
                elif c == "{" and dollars:
                    j = i + 1
                    while j < len(text) and text[j] == "{":
                        j += 1
                    # outside raw strings "{{" is a literal brace
                    opens = (j - i) % 2 == 1 if quotes < 3 else j - i >= dollars
                    i = j
                    if opens:
                        hole = 1 if quotes < 3 else dollars
                        break
                elif c == "\n" and quotes == 1 and not verbatim:
                    break
                else:
                    i += 1
            blank(start, min(i - hole, len(text)))
            if hole:
                stack.append(string)
                string = None
            else:
                i += 1 if verbatim or i >= len(text) or text[i] == "\n" else quotes
                string = None
            continue
        m = _TOKEN.search(text, i)
        if not m:
            break
        token, i = m.group(), m.end()
        if m.group("string"):
            prefix = token.rstrip('"')
            quotes, verbatim = len(token) - len(prefix), "@" in prefix
            if verbatim:
                i = m.start() + len(prefix) + 1  # a quote right after may be "" inside
                string = (1, prefix.count("$"), True)
            elif quotes == 2 or quotes >= 6:
                pass  # an empty string
            else:
                string = (quotes, prefix.count("$"), False)
        elif token == "//":
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            blank(m.start(), end)
            i = end
        elif token == "/*":
            end = text.find("*/", i)
            end = len(text) if end < 0 else end + 2
            blank(m.start(), end)
            i = end
        elif token[0] == "'":
            blank(m.start() + 1, m.end() - 1)
        elif token[0] == "{":
            stack.extend([None] * len(token))
        else:
            for n in range(len(token)):
                if stack:
                    opened = stack.pop()
                    if opened:  # the end of a hole: back inside its string
                        string = opened
                        i = m.start() + n + (opened[1] if opened[0] >= 3 else 1)
                        break
    return "".join(out)


_STRING = r'(?:@"(?P<verbatim>[^"\n]*)"(?!")|"(?P<plain>(?:[^"\\\n]|\\[\\"\'])*)")'
_CONSTANT = r"(?P<name>(?:[A-Za-z_]\w*\s*\.\s*)*[A-Za-z_]\w*)"
# nameof(X.Y) is the text "Y"
_NAMEOF = r"nameof\s*\(\s*(?:[A-Za-z_]\w*\s*\.\s*)*(?P<nameof>[A-Za-z_]\w*)\s*\)"
_ARGUMENT = re.compile(r"\s*(?:%s|%s|%s)\s*(?=[,)])" % (_STRING, _NAMEOF, _CONSTANT))
_LITERAL = re.compile(r"\s*(?:%s)" % _STRING)
_DECLARED = re.compile(r"\b(?:const|static\s+readonly|readonly\s+static)\s+string\s+(?P<name>[A-Za-z_]\w*)\s*=\s*")
_VALUE = re.compile(r"(?:%s|%s)\s*(?=;|,)" % (_STRING, _NAMEOF))
_METHODS = r"(?P<method>GetEnvironmentVariables?|ExpandEnvironmentVariables)\s*\("
_CALL = re.compile(r"(?<![\w.])(?:(?:global\s*::\s*)?System\s*\.\s*)?Environment\s*\.\s*" + _METHODS)
_STATIC = re.compile(r"\busing\s+static\s+(?:global::)?System\.Environment\s*;")
_GLOBAL = re.compile(r"\bglobal\s+using\s+static\s+(?:global::)?System\.Environment\s*;")
# a method of the same name declared in the file, told apart by what it returns
_RETURNS_STRING = re.compile(r"\bstring\??\s+$")
_RETURNS_MAP = re.compile(r"\b(?:(?:IReadOnly|I)?Dictionary(?:<[^<>\n]*>)?|Hashtable)\??\s+$")
_BARE = re.compile(r"(?<![\w.])" + _METHODS)
# the string given to ExpandEnvironmentVariables, and each %NAME% in it
_EXPANDED = re.compile(r'\s*(?:@"(?P<verbatim>(?:[^"]|"")*)"|"(?P<plain>(?:\\.|[^"\\\n])*)")\s*\)')
_PERCENT = re.compile(r"%([A-Za-z_]\w*(?:\(\w+\))?)%")
# GetEnvironmentVariables()["NAME"], possibly "as string" before a fallback
_INDEX = re.compile(r"\s*\[")
_INDEX_END = re.compile(r"\s*\](?:\s*as\s+string\b)?")
_FALLBACK = re.compile(r"\s*\?\?=?")
_THROWS = re.compile(r"\s*throw\b")
_END = re.compile(r"\s*[),;\]}:]")


def _unquoted(m: "re.Match[str]") -> str:
    return m.group("verbatim") if m.group("verbatim") is not None else m.group("plain")


def constants(files: Sequence[Tuple[str, str]]) -> Dict[str, Optional[str]]:
    """String constants by name; None where the project gives a name two values."""
    found: Dict[str, Set[str]] = {}
    for _, text in files:
        if "const" not in text and "readonly" not in text:
            continue
        code = _strip(text)
        for m in _DECLARED.finditer(code):
            value = _VALUE.match(text, m.end())
            if value:
                nameof = value.group("nameof")
                found.setdefault(m.group("name"), set()).add(nameof or _unquoted(value))
    return {name: next(iter(v)) if len(v) == 1 else None for name, v in found.items()}


def imports_globally(files: Sequence[Tuple[str, str]]) -> bool:
    """Whether any file makes System.Environment's methods bare names everywhere."""
    return any("System.Environment" in text and _GLOBAL.search(_strip(text)) for _, text in files)


def is_msbuild_file(name: str) -> bool:
    name = name.lower()
    return name.endswith(".csproj") or name == "directory.build.props"


def msbuild_imports(data: bytes) -> bool:
    """Whether a project file has a static Using item for System.Environment.

    Raises ET.ParseError, LookupError or ValueError for XML that cannot be read."""
    for element in ET.fromstring(data).iter():
        if element.tag.rsplit("}", 1)[-1] != "Using":
            continue
        static = element.get("Static") or "".join(
            child.text or "" for child in element if child.tag.rsplit("}", 1)[-1] == "Static")
        included = element.get("Include", "").split(";")
        if static.strip().lower() == "true" and any(
                item.strip() in ("System.Environment", "global::System.Environment") for item in included):
            return True
    return False


def scan_csharp(path: str, text: str, shared: Optional[Dict[str, Optional[str]]] = None,
                everywhere: bool = False) -> List[Read]:
    if "GetEnvironmentVariable" not in text and "ExpandEnvironmentVariables" not in text:
        return []
    code = _strip(text)
    local = constants([(path, text)])
    shared = shared or {}
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    closes: Dict[int, int] = {}  # "(" -> offset past the ")" closing it
    open_at: List[int] = []
    for bracket in re.finditer(r"[()]", code):
        if bracket.group() == "(":
            open_at.append(bracket.start())
        elif open_at:
            closes[open_at.pop()] = bracket.end()
    calls = list(_CALL.finditer(code))
    bare = []
    own = set()  # methods this file declares itself
    for m in _BARE.finditer(code):
        returns = _RETURNS_MAP if m.group("method") == "GetEnvironmentVariables" else _RETURNS_STRING
        if returns.search(code, max(0, m.start() - 80), m.start()):
            own.add(m.group("method"))
        else:
            bare.append(m)
    # a file with its own method of that name calls that one, not the global import
    static = bool(_STATIC.search(code))
    calls += [m for m in bare if static or everywhere and m.group("method") not in own]
    reads: List[Read] = []
    def add(m: "re.Match[str]", name: Optional[str], end: int) -> None:
        """Record a read of name whose expression stops at end; look for ?? after it."""
        default, required = None, False
        fallback = _FALLBACK.match(code, end)
        if fallback:
            if _THROWS.match(code, fallback.end()):
                required = True
            else:
                value = _LITERAL.match(text, fallback.end())
                if value and _END.match(code, value.end()):
                    default = _unquoted(value)
        line = bisect_right(starts, m.start())
        reads.append(Read(name, path, line, required, default, default is not None))

    for m in sorted(calls, key=lambda m: m.start()):
        method, after = m.group("method"), closes.get(m.end() - 1, len(code))
        line = bisect_right(starts, m.start())
        if method == "ExpandEnvironmentVariables":
            string = _EXPANDED.match(text, m.end())
            if string:
                value = string.group("verbatim")
                names = _PERCENT.findall(string.group("plain") if value is None else value)
                reads.extend(Read(name, path, line, False) for name in names)
            else:
                reads.append(Read(None, path, line, False))
        elif method == "GetEnvironmentVariables":
            index = _INDEX.match(code, after)
            if not index:
                continue  # the whole map, no name to check
            key = _LITERAL.match(text, index.end())
            end = _INDEX_END.match(code, key.end()) if key else None
            if key and end:
                add(m, _unquoted(key), end.end())
            else:
                reads.append(Read(None, path, line, False))
        else:
            name = None
            argument = _ARGUMENT.match(text, m.end())
            if argument and code.startswith(text[argument.end()], argument.end()):
                if argument.group("name") is None:
                    name = argument.group("nameof") or _unquoted(argument)
                else:
                    key_name = re.split(r"\s*\.\s*", argument.group("name"))[-1]
                    # across files only PascalCase or CAPS names are constants; a
                    # camelCase one is far more likely a variable or a parameter
                    name = local.get(key_name, shared.get(key_name) if key_name[:1].isupper() else None)
            add(m, name, after)
    return reads
