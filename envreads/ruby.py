"""Find ENV reads in Ruby code and in the ERB tags of templates and YAML."""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import List, Optional, Tuple

from .model import Read

RUBY_EXT = {".rb", ".rake", ".ru", ".gemspec"}
RUBY_FILES = {"Gemfile", "Rakefile", "Guardfile", "Capfile", "Vagrantfile", "Fastfile"}
TEMPLATE_EXT = {".erb", ".yml", ".yaml"}

_PAIRS = {"(": ")", "[": "]", "{": "}", "<": ">"}
_HEREDOC = re.compile(r"<<([~-]?)(['\"`]?)([A-Za-z_]\w*)\2")
_PERCENT = re.compile(r"%([qQwWiIxsr]?)([^\w\s=])")
# after one of these, a "/" or "%" starts a literal and is not an operator
_BEFORE_LITERAL = re.compile(
    r"(?:^|[(\[{,;=!~&|?:+\-*<>]|\b(?:and|or|not|if|unless|when|while|until|return|then|else))\s*$")

# "gsub /'/, x": a regex passed without parentheses. Only one holding a quote or
# "#" is taken, since no other can upset what follows.
_COMMAND = re.compile(r"[A-Za-z_]\w*[?!]?[ \t]+$")
_BARE_REGEX = re.compile(
    r"""/(?![ \t=])(?=(?:[^/\\\n]|\\.)*?['"`#])(?:[^/\\\n]|\\.)*/[imxouesn]*"""
    r"""(?=[ \t]*(?:$|[,)\]}#.]|(?:then|do|and|or|if|unless)\b))""", re.M)


class _Lexer:
    """Blank out comments and string contents, keeping offsets and `#{...}` code."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.out = list(text)

    def blank(self, a: int, b: int) -> None:
        self.out[a:b] = [c if c == "\n" else " " for c in self.out[a:b]]

    def line_end(self, i: int) -> int:
        end = self.text.find("\n", i)
        return len(self.text) if end < 0 else end

    def string(self, i: int, close: str, interpolate: bool, opener: str = "") -> int:
        """From just inside a literal to just past its closing character."""
        text, start, depth = self.text, i, 0
        while i < len(text):
            c = text[i]
            if c == "\\":
                i += 2
                continue
            if interpolate and text.startswith("#{", i):
                self.blank(start, i)
                i = start = self.code(i + 2, inside=True)
                continue
            if c == close:
                if not depth:
                    break
                depth -= 1
            elif c == opener:
                depth += 1
            i += 1
        self.blank(start, min(i, len(text)))
        return i + 1

    def heredocs(self, i: int, waiting: List[Tuple[str, str]]) -> int:
        """Skip the bodies that start at offset i."""
        text = self.text
        for tag, quote in waiting:
            start = i
            while i < len(text):
                end = self.line_end(i)
                if text[i:end].strip() == tag:
                    break
                i = end + 1
            stop = min(i, len(text))
            if quote != "'":
                j = text.find("#{", start, stop)
                while j >= 0:
                    k = j
                    while k > start and text[k - 1] == "\\":
                        k -= 1
                    if (j - k) % 2:  # "\#{" is literal text
                        j = text.find("#{", j + 2, stop)
                        continue
                    self.blank(start, j)
                    start = self.code(j + 2, inside=True)
                    j = text.find("#{", start, stop)
            self.blank(start, stop)
            i = self.line_end(stop) + 1
        return i

    def code(self, i: int, inside: bool = False) -> int:
        """Walk code; inside an interpolation, stop past its closing brace."""
        text = self.text
        depth = 0
        waiting: List[Tuple[str, str]] = []
        while i < len(text):
            c = text[i]
            line_start = i == 0 or text[i - 1] == "\n"
            before = text[max(0, i - 20):i].rsplit("\n", 1)[-1]  # same line only
            if c == "\n":
                i += 1
                if waiting:
                    i = self.heredocs(i, waiting)
                    waiting = []
            elif c == "#":
                end = self.line_end(i)
                self.blank(i, end)
                i = end
            elif line_start and text.startswith("=begin", i):
                end = text.find("\n=end", i)
                end = len(text) if end < 0 else self.line_end(end + 1)
                self.blank(i, end)
                i = end
            elif line_start and text[i:self.line_end(i)].rstrip() == "__END__":
                self.blank(i, len(text))
                break
            elif c in "'\"`":
                if before.endswith("$"):
                    i += 1
                else:
                    i = self.string(i + 1, c, c != "'")
            elif c == "?" and text[i + 1:i + 2] in ("'", '"', "#", "`") and _BEFORE_LITERAL.search(before):
                i += 2
            elif c == "<" and _HEREDOC.match(text, i):
                m = _HEREDOC.match(text, i)
                assert m
                if m.group(1) or m.group(2) or m.group(3).isupper():
                    waiting.append((m.group(3), m.group(2)))
                i = m.end()
            elif c == "%" and _PERCENT.match(text, i) and _BEFORE_LITERAL.search(before):
                m = _PERCENT.match(text, i)
                assert m
                opener = m.group(2)
                i = self.string(m.end(), _PAIRS.get(opener, opener), m.group(1) not in ("q", "w", "i", "s"),
                                opener if opener in _PAIRS else "")
            elif c == "/" and (_BEFORE_LITERAL.search(before) and self._closes(i)
                              or _COMMAND.search(before) and _BARE_REGEX.match(text, i)):
                i = self.string(i + 1, "/", True)
            else:
                if c == "{":
                    depth += 1
                elif c == "}":
                    if inside and not depth:
                        return i + 1
                    depth -= 1
                i += 1
        return len(text)

    def _closes(self, i: int) -> bool:
        j, end = i + 1, self.line_end(i)
        while j < end:
            if self.text[j] == "/":
                return True
            j += 2 if self.text[j] == "\\" else 1
        return False


_ENV = re.compile(r"(?<![\w$@.:])(?:::)?ENV\b")
_STRING = r"""(?:'(?P<sq>[^'\\\n]*)'|"(?P<dq>(?:[^"\\\n#]|#(?!\{))*)")"""
_NUMBER = r"(?P<num>-?\d[\d_]*(?:\.\d+)?)(?![\w.])"
_LITERAL = re.compile(r"\s*(?:%s|%s|(?P<word>true|false)\b)" % (_STRING, _NUMBER))
_NAME_ARG = re.compile(r"\s*" + _STRING)
_METHOD = re.compile(r"\.(fetch_values|fetch|key\?|has_key\?|include\?|member\?|values_at|slice)(?![\w?])[ \t]*(\()?")
_OR = re.compile(r"[ \t]*(\|\|=?)")
_ASSIGN = re.compile(r"[ \t]*=(?![=~>])")
# ENV["A"], ENV["B"] = x, y
_MULTI_ASSIGN = re.compile(
    r"(?m)^[ \t]*(?:(?:::)?ENV\[[^\]\n]*\][ \t]*,[ \t]*)+(?:::)?ENV\[[^\]\n]*\][ \t]*=(?![=~>])")
_BLOCK = re.compile(r"[ \t]*(?:\{|do\b)")
_LITERAL_BLOCK = re.compile(r"[ \t]*(?:\{|do\b)\s*(?:%s|%s)\s*(?:\}|end\b)" % (_STRING, _NUMBER))


def _value(m: "re.Match[str]") -> Tuple[str, bool]:
    groups = m.groupdict()
    if groups.get("num") is not None:
        return groups["num"].replace("_", ""), True
    for key in ("sq", "dq", "word"):
        if groups.get(key) is not None:
            return groups[key], False
    return "", False


def _ends_expression(text: str, at: int) -> bool:
    """Whether a literal default is the whole fallback, not `5 * 60` or `"a" + x`."""
    rest = text[at:text.find("\n", at) if "\n" in text[at:] else len(text)].lstrip()
    return not rest or rest[0] in ")]},;#%-" and not rest.startswith("- ") or bool(
        re.match(r"(?:\.to_[a-z]+|if|unless|do|then|and|or)\b|\|\||&&|[=!<>]=|\?\s|:\s", rest))


def _closing(code: str, at: int) -> int:
    """The index past the bracket that closes the one at offset at, or -1."""
    depth = 0
    for i in range(at, len(code)):
        if code[i] == "[":
            depth += 1
        elif code[i] == "]":
            depth -= 1
            if not depth:
                return i + 1
    return -1


def _reads(path: str, text: str, code: str, line_of) -> List[Read]:
    reads: List[Read] = []
    assigned = [m.span() for m in _MULTI_ASSIGN.finditer(code)]
    for m in _ENV.finditer(code):
        if any(a <= m.start() < b for a, b in assigned):
            continue
        at, line = m.end(), line_of(m.start())

        def add(name: Optional[str], required: bool, default: Optional[str] = None, number: bool = False) -> None:
            reads.append(Read(name, path, line, required, default, default is not None, number=number))

        if code.startswith("[", at):
            arg = _NAME_ARG.match(text, at + 1)
            close = re.compile(r"\s*\]").match(text, arg.end()) if arg else None
            if not arg or not close:
                end = _closing(code, at)
                if end < 0 or not _ASSIGN.match(code, end):
                    add(None, False)
                continue
            name, end = _value(arg)[0], close.end()
            fallback = _OR.match(code, end)
            if fallback:
                literal = _LITERAL.match(text, fallback.end())
                if literal and _ends_expression(text, literal.end()):
                    add(name, False, *_value(literal))
                else:
                    add(name, False)
            elif not _ASSIGN.match(code, end):
                add(name, False)
            continue
        method = _METHOD.match(code, at)
        if not method:
            continue
        kind, paren, end = method.group(1), method.group(2), method.end()
        if kind in ("values_at", "slice", "fetch_values"):
            while True:
                arg = _NAME_ARG.match(text, end)
                if not arg:
                    if not re.compile(r"\s*\)").match(text, end):
                        add(None, False)
                    break
                add(_value(arg)[0], kind == "fetch_values")
                comma = re.compile(r"\s*,").match(text, arg.end())
                if not comma:
                    break
                end = comma.end()
            continue
        arg = _NAME_ARG.match(text, end)
        if not arg:
            add(None, False)
            continue
        name, end = _value(arg)[0], arg.end()
        if kind != "fetch":
            add(name, False)
            continue
        comma = re.compile(r"[ \t]*,").match(code, end)
        if comma:
            literal = _LITERAL.match(text, comma.end())
            if literal and _ends_expression(text, literal.end()):
                add(name, False, *_value(literal))
            else:
                add(name, False)
            continue
        if paren:
            close = re.compile(r"\s*\)").match(code, end)
            end = close.end() if close else end
        if _BLOCK.match(code, end):
            literal = _LITERAL_BLOCK.match(text, end)
            if literal:
                add(name, False, *_value(literal))
            else:
                add(name, False)
        elif _OR.match(code, end):
            add(name, True)  # fetch raises before the fallback is reached
        else:
            add(name, True)
    return reads


def _line_of(text: str):
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    return lambda at: bisect_right(starts, at)


def scan_ruby(path: str, text: str) -> List[Read]:
    lexer = _Lexer(text)
    lexer.code(0)
    return _reads(path, text, "".join(lexer.out), _line_of(text))


_TAG = re.compile(r"<%(?![%#])[-=]?(.*?)-?%>", re.S)


def scan_template(path: str, text: str) -> List[Read]:
    """Reads inside <% %> tags. In YAML, a tag on a commented line is skipped."""
    yaml = path.endswith((".yml", ".yaml"))
    line_of = _line_of(text)
    reads: List[Read] = []
    for tag in _TAG.finditer(text):
        start = text.rfind("\n", 0, tag.start()) + 1
        if yaml and text[start:tag.start()].lstrip().startswith("#"):
            continue
        offset = line_of(tag.start(1)) - 1
        reads.extend(
            Read(r.name, r.path, r.line + offset, r.required, r.default, r.has_default, number=r.number)
            for r in scan_ruby(path, tag.group(1)))
    return reads
