"""Find environment reads in PHP code and Blade templates."""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import Dict, List, Optional, Tuple

from .model import Read

PHP_EXT = {".php", ".phtml"}

_OPEN = re.compile(r"<\?(?:php(?=\s|$)|=|(?![a-zA-Z]))", re.I)
# Blade: comments, echo tags, @php blocks and the arguments of directives are code
_BLADE = re.compile(
    r"(?P<comment>\{\{--.*?(?:--\}\}|\Z))"
    r"|(?P<verbatim>(?<!@)@verbatim\b.*?(?:@endverbatim\b|\Z))"
    r"|(?P<tag><\?(?:php(?=\s|$)|=))"
    r"|(?P<raw>(?<!@)\{!!)"
    r"|(?P<echo>(?<!@)\{\{)"
    r"|(?P<block>(?<![@\w])@php\b(?![ \t]*\())"
    r"|(?P<directive>(?<![@\w])@\w+[ \t]*(?=\())", re.S)
_HEREDOC = re.compile(r"<<<[ \t]*([\"']?)([A-Za-z_\x80-\uffff][\w\x80-\uffff]*)\1\r?\n")

# $_ENV inside a double-quoted string or heredoc: {$_ENV['X']} or $_ENV[X]
_INTERPOLATED = re.compile(
    r"""(?<!\\)(?:\{\$_ENV\[\s*(?:'(\w+)'|"(\w+)")\s*\]|\$_ENV\[(\w+)\])""")


class _Lexer:
    """Blank out text outside PHP, comments and string contents, keeping offsets."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.out = list(text)
        self.interpolated: List[Tuple[int, str]] = []

    def blank(self, a: int, b: int) -> None:
        self.out[a:b] = [c if c == "\n" else " " for c in self.out[a:b]]

    def interpolations(self, a: int, b: int) -> None:
        """Note the reads that start in the string contents between a and b."""
        for m in _INTERPOLATED.finditer(self.text, a, min(b + 200, len(self.text))):
            if m.start() >= b:
                break
            self.interpolated.append((m.start(), m.group(1) or m.group(2) or m.group(3)))

    def line_end(self, i: int) -> int:
        end = self.text.find("\n", i)
        return len(self.text) if end < 0 else end

    def code(self, i: int, stop: str) -> int:
        """Walk code from i and return the index past `stop`, outside any bracket.

        stop is "?>", "}}", "!!}", "@endphp" or ")" for directive arguments,
        where i is at the opening parenthesis; for ")" it returns -1 if the
        arguments never close.
        """
        text = self.text
        depth = 0
        while i < len(text):
            c = text[i]
            if stop != ")" and not (depth and stop == "}}") and text.startswith(stop, i):
                return i + len(stop)
            if c in "'\"`":
                j = i + 1
                while j < len(text) and text[j] != c:
                    j += 2 if text[j] == "\\" else 1
                if c != "'":
                    self.interpolations(i + 1, min(j, len(text)))
                self.blank(i + 1, min(j, len(text)))
                i = j + 1
            elif text.startswith("//", i) or c == "#" and text[i + 1:i + 2] != "[":
                end = self.line_end(i)
                if stop == "?>":  # a closing tag ends a line comment
                    close = text.find("?>", i, end)
                    end = end if close < 0 else close
                self.blank(i, end)
                i = end
            elif text.startswith("/*", i):
                close = text.find("*/", i + 2)
                end = len(text) if close < 0 else close + 2
                self.blank(i, end)
                i = end
            elif c == "<" and _HEREDOC.match(text, i):
                m = _HEREDOC.match(text, i)
                assert m
                last = re.compile(r"^[ \t]*%s(?![\w\x80-\uffff])" % m.group(2), re.M).search(text, m.end())
                if m.group(1) != "'":
                    self.interpolations(m.end(), last.start() if last else len(text))
                self.blank(m.end(), last.start() if last else len(text))
                i = last.end() if last else len(text)
            else:
                if c in "([{":
                    depth += 1
                elif c in ")]}":
                    depth -= 1
                    if stop == ")" and depth <= 0:
                        return i + 1
                i += 1
        return -1 if stop == ")" else len(text)

    def php(self) -> None:
        i = 0
        while i < len(self.text):
            tag = _OPEN.search(self.text, i)
            self.blank(i, tag.start() if tag else len(self.text))
            if not tag:
                break
            i = self.code(tag.end(), "?>")

    def blade(self) -> None:
        i = 0
        while i < len(self.text):
            m = _BLADE.search(self.text, i)
            self.blank(i, m.start() if m else len(self.text))
            if not m:
                break
            kind = m.lastgroup
            if kind in ("comment", "verbatim"):
                self.blank(m.start(), m.end())
                i = m.end()
            elif kind == "directive":
                self.blank(m.start(), m.end())
                found = len(self.interpolated)
                i = self.code(m.end(), ")")
                if i < 0:  # "@name (" in prose, not a directive: go on after it
                    del self.interpolated[found:]
                    self.out[m.end():] = self.text[m.end():]
                    i = m.end()
            else:
                stop = {"tag": "?>", "raw": "!!}", "echo": "}}", "block": "@endphp"}[kind]
                i = self.code(m.end(), stop)


_CALL = re.compile(
    r"(?<![\w$>:\\])\\?(?:(?P<func>getenv|env)|(?:Illuminate\\Support\\)?(?P<facade>Env::get))\s*\(")
_DECLARED = re.compile(r"\b(?:function|new)\s*&?\s*$")
_SUPER = re.compile(r"\$_ENV\s*\[")
_UNSET = re.compile(r"(?<![\w$>:])unset\s*\([^;]*")
_STRING = r"""(?:'(?P<sq>[^'\\\n]*)'|"(?P<dq>[^"\\\n$]*)")"""
_NAME = re.compile(r"\s*" + _STRING)
_LITERAL = re.compile(
    r"\s*(?:%s|(?P<num>-?\d[\d_]*(?:\.\d+)?)(?![\w.])|(?P<word>(?i:true|false|null))\b)" % _STRING)
_FALLBACK = re.compile(r"\s*(\?:|\?\?=?)")
_ARG_END = re.compile(r"\s*[,)]")
_EXPR_END = re.compile(r"\s*(?:[),;\]}]|\?>|!!\}|:(?!:)|@endphp|\Z)")
_ASSIGN = re.compile(r"\s*=(?![=>])")


def _literal(text: str, code: str, at: int, end: "re.Pattern[str]") -> Tuple[Optional[str], bool]:
    """(default, is a number) for a literal that is the whole expression at `at`."""
    m = _LITERAL.match(text, at)
    if not m or not end.match(code, m.end()):
        return None, False
    if m.group("num") is not None:
        return m.group("num").replace("_", ""), True
    if m.group("word") is not None:
        word = m.group("word").lower()
        return None if word == "null" else word, False
    return m.group("sq") if m.group("sq") is not None else m.group("dq"), False


def scan_php(path: str, text: str) -> List[Read]:
    lexer = _Lexer(text)
    if path.endswith(".blade.php"):
        lexer.blade()
    else:
        lexer.php()
    code = "".join(lexer.out)
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    reads: List[Read] = []

    def add(at: int, name: Optional[str], default: Optional[str] = None, number: bool = False) -> None:
        # PHP hands back null or false for an unset name, so no read is "required"
        reads.append(Read(name, path, bisect_right(starts, at), False, default, default is not None,
                          number=number))

    closes: Dict[int, int] = {}  # opening bracket -> offset past the one closing it
    open_at: List[int] = []
    for bracket in re.finditer(r"[()\[\]]", code):
        if bracket.group() in "([":
            open_at.append(bracket.start())
        elif open_at:
            closes[open_at.pop()] = bracket.end()

    for m in _CALL.finditer(code):
        if _DECLARED.search(code, max(0, m.start() - 40), m.start()):
            continue
        func = m.group("func")
        arg = _NAME.match(text, m.end())
        if not arg or not _ARG_END.match(code, arg.end()):
            if not code[m.end():].lstrip().startswith(")"):  # getenv() lists everything
                add(m.start(), None)
            continue
        name = arg.group("sq") if arg.group("sq") is not None else arg.group("dq")
        end = _ARG_END.match(code, arg.end())
        assert end
        default, number = None, False
        if end.group().endswith(","):
            if func != "getenv":  # getenv's second argument is a flag
                default, number = _literal(text, code, end.end(), _ARG_END)
            at = closes.get(m.end() - 1, len(code))
        else:
            at = end.end()
        fallback = _FALLBACK.match(code, at)
        # "??" never fires after getenv, which returns false and not null
        if fallback and default is None and (func != "getenv" or fallback.group(1) == "?:"):
            default, number = _literal(text, code, fallback.end(), _EXPR_END)
        add(m.start(), name, default, number)

    for at, name in lexer.interpolated:
        add(at, name)

    unset = [m.span() for m in _UNSET.finditer(code)]
    for m in _SUPER.finditer(code):
        arg = _NAME.match(text, m.end())
        close = re.compile(r"\s*\]").match(code, arg.end()) if arg else None
        if any(a <= m.start() < b for a, b in unset):
            continue
        if not arg or not close:
            end_at = code.find("]", m.end())
            if end_at < 0 or not _ASSIGN.match(code, end_at + 1):
                add(m.start(), None)
            continue
        if _ASSIGN.match(code, close.end()):
            continue
        fallback = _FALLBACK.match(code, close.end())
        default, number = _literal(text, code, fallback.end(), _EXPR_END) if fallback else (None, False)
        add(m.start(), arg.group("sq") if arg.group("sq") is not None else arg.group("dq"), default, number)
    return sorted(reads, key=lambda r: r.line)
