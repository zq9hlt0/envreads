"""Find strict parameter expansions in sh/Bash without running the script."""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import List, Optional, Tuple

from .compose import HOST_VARS
from .model import Read

SHELL_EXT = {'.sh', '.bash'}
_SHEBANG = re.compile(r'#!\s*(?:\S*/)?(?:env\s+(?:-S\s+)?)?(?:\S*/)?(?:sh|bash|dash|ash|ksh)(?:\s|$)')
_NAME = r'[A-Za-z_][A-Za-z0-9_]*'
_PARAM = re.compile('(' + _NAME + r')(:?[?=+-])')
_ASSIGN = re.compile('(' + _NAME + r')(?:\[[^\]]+\])?\+?=')
_PLAIN = re.compile(r'[-\w./:@%,+]+\Z')
_HERE = re.compile(r'''<<(-?)[ \t]*((?:[\w.-]|'[^'\n]*'|"[^"\n]*"|\\[^\n])+)(?=[ \t\n;&|()<>]|$)''')
_AMBIENT = HOST_VARS | {'BASHOPTS', 'BASH_VERSION', 'EUID', 'HOSTNAME', 'IFS', 'LINENO',
                        'LOGNAME', 'OLDPWD', 'OPTARG', 'OPTIND', 'PPID', 'SHLVL', 'UID',
                        'BASH_SOURCE', 'FUNCNAME', 'RANDOM', 'SECONDS', 'ZSH_VERSION',
                        'KSH_VERSION'}
# build-tool launchers that are generated and copied into projects as they are
WRAPPERS = frozenset({'mvnw', 'gradlew'})


def _own_value(name: str, raw: str) -> bool:
    """NAME="${NAME:-x}" passes the environment's value on; it does not replace it."""
    return re.search(r'\$\{?' + name + r'(?![A-Za-z0-9_])', raw) is not None


def has_shell_shebang(first: str) -> bool:
    return _SHEBANG.match(first) is not None


def _literal(word: str, quoted: bool) -> Optional[str]:
    # Compare plain values and one layer of simple shell quoting. Skip values
    # that need expansion, concatenation, splitting or shell-specific rules.
    if not word or _PLAIN.fullmatch(word):
        return word
    if (len(word) >= 2 and word[0] == word[-1] and (word[0] == '"' or (word[0] == "'" and not quoted))
            and not any(c in word[1:-1] for c in (word[0], '\\', '\n'))
            and (word[0] == "'" or not any(c in word[1:-1] for c in '$`'))):
        return word[1:-1]
    return None


class _Script:
    def __init__(self, text: str, path: str) -> None:
        self.text = text
        self.path = path
        self.lines = [m.start() for m in re.finditer('\n', text)]
        self.assigned = set()
        self.reads: List[Read] = []

    def _quote(self, i: int, char: str, ansi: bool = False) -> int:
        """Skip single or legacy backtick quotes (and Bash $'...' quotes)."""
        s = self.text
        escaped = char == '`' or ansi
        i += 1
        while i < len(s):
            if s[i] == char:
                return i + 1
            i += 2 if escaped and s[i] == '\\' else 1
        return len(s)

    def _end(self, i: int, stop: str, quote: str = '', depth: int = 0,
             arithmetic: bool = False) -> int:
        """Find the end of a braced parameter or parenthesized substitution."""
        s = self.text
        if depth > 48:
            return len(s)
        initial = quote
        here = []
        while i < len(s):
            c = s[i]
            if c == stop and quote == initial:
                return i
            if c == '\\':
                i += 2
            elif c == '"':
                quote = '' if quote else c
                i += 1
            elif s.startswith("$'", i) and not quote:
                i = self._quote(i + 1, "'", ansi=True)
            elif (c == "'" and not quote) or c == '`':
                i = self._quote(i, c)
            elif stop == ')' and not quote and c == '#' and s[i - 1] in ' \t\n;|&(':
                end = s.find('\n', i)
                i = end if end >= 0 else len(s)
            elif s.startswith('${', i):
                i = self._end(i + 2, '}', quote, depth + 1) + 1
            elif s.startswith('$((', i):
                i = self._end(i + 3, ')', depth=depth + 1, arithmetic=True) + 2
            elif s.startswith('$(', i) or (c == '(' and stop == ')' and not quote):
                i = self._end(i + (2 if c == '$' else 1), ')', depth=depth + 1,
                              arithmetic=arithmetic) + 1
            elif stop == ')' and not (quote or arithmetic) and s.startswith('<<<', i):
                i += 3
            elif stop == ')' and not (quote or arithmetic) and s.startswith('<<', i):
                spec = self._here_start(i)
                if spec is None:
                    return len(s)
                i, delimiter, tabs, quoted = spec
                here.append((delimiter, tabs, quoted))
            elif here and c == '\n' and not quote:
                for delimiter, tabs, quoted in here:
                    i = self._here_end(i + 1, delimiter, tabs, quoted, collect=False)
                here.clear()
                i += 1
            else:
                i += 1
        return len(s)

    def _command_end(self, i: int) -> int:
        if self.text.startswith('$((', i):
            return self._end(i + 3, ')', arithmetic=True) + 2
        return self._end(i + 2, ')') + 1

    def _param(self, i: int, end: int, quoted: bool) -> None:
        m = _PARAM.match(self.text, i + 2, end)
        if not m:
            return
        name, op = m.groups()
        if op.endswith('?'):
            self.reads.append(Read(name, self.path, bisect_right(self.lines, i) + 1, True,
                                   accepts_empty=op == '?'))
        elif op.endswith(('-', '=')):
            default = _literal(self.text[m.end():end], quoted)
            self.reads.append(Read(name, self.path, bisect_right(self.lines, i) + 1, False,
                                   default, True))

    def _words(self, words: List[str], raws: List[str]) -> None:
        """Collect ordinary assignment targets, not KEY=value arguments to arbitrary commands."""
        i = 0
        while i < len(words):
            word = words[i]
            if word in ('if', 'then', 'else', 'elif', 'while', 'until', 'do', '!', '{', 'time', 'builtin', 'command'):
                i += 1
            else:
                m = _ASSIGN.match(word)
                if not m:
                    break
                if not _own_value(m.group(1), raws[i][m.end():]):
                    self.assigned.add(m.group(1))
                i += 1
        if i == len(words):
            return
        cmd, args = words[i], words[i + 1:]
        first = i + 1
        if cmd in ('for', 'select'):
            args = args[:1]
        elif cmd not in ('local', 'declare', 'typeset', 'export', 'readonly'):
            # Bare export/readonly only mark an existing name, not assign it.
            if cmd == 'read':
                takes_value = False
                for n, arg in enumerate(args):
                    if takes_value:
                        takes_value = False
                    elif arg.startswith('-'):
                        takes_value = arg[-1] in 'dinNptu'
                    elif re.fullmatch(_NAME, arg):
                        self.assigned.add(arg)
            return
        for n, arg in enumerate(args):
            m = _ASSIGN.match(arg)
            if m:
                if not _own_value(m.group(1), raws[first + n][m.end():]):
                    self.assigned.add(m.group(1))
            elif cmd in ('local', 'declare', 'typeset', 'for', 'select') and re.fullmatch(_NAME, arg):
                self.assigned.add(arg)

    def _here_start(self, i: int) -> Optional[Tuple[int, str, bool, bool]]:
        """(end of word, delimiter, strip tabs, quoted) for a simple here-doc."""
        m = _HERE.match(self.text, i)
        if m is None:
            return None
        raw = m.group(2)
        quoted = any(c in raw for c in "\"'\\")
        if raw[0] in ('"', "'") and raw.endswith(raw[0]) and raw[0] not in raw[1:-1]:
            delimiter = raw[1:-1]
            if raw[0] == '"' and '\\' in delimiter:
                return None
        elif '"' in raw or "'" in raw:
            return None
        else:
            delimiter = re.sub(r'\\(.)', r'\1', raw)
        return m.end(), delimiter, bool(m.group(1)), quoted

    def _here_end(self, start: int, delimiter: str, tabs: bool, quoted: bool,
                  collect: bool) -> int:
        """Skip through the delimiter line; return the offset of its newline."""
        s = self.text
        i = start
        while i < len(s):
            line_start, joined = i, ''
            while True:
                j = s.find('\n', i)
                if j < 0:
                    j = len(s)
                line = s[i:j]
                if not quoted and j < len(s) and (len(line) - len(line.rstrip('\\'))) % 2:
                    joined += line[:-1]
                    i = j + 1
                else:
                    joined += line
                    break
            if (joined.lstrip('\t') if tabs else joined) == delimiter:
                if collect and not quoted:
                    self._here_reads(start, line_start)
                return j
            i = j + 1
        return len(s)

    def _here_reads(self, i: int, end: int) -> None:
        """An unquoted here-doc expands dollars even inside ordinary quotes."""
        s = self.text
        while i < end:
            if s[i] == '\\' and s[i + 1:i + 2] in ('\\', '$', '`', '\n'):
                i += 2
            elif s.startswith('${', i):
                j = self._end(i + 2, '}')
                if j < end:
                    self._param(i, j, False)
                i = j + 1
            elif s.startswith('$(', i):
                i = self._command_end(i)
            elif s[i] == '`':
                i = self._quote(i, '`')
            elif s.startswith('$$', i):
                i += 2
            else:
                i += 1

    def scan(self) -> None:
        s = self.text
        i = 0
        words: List[str] = []
        raws: List[str] = []  # the same words as written
        word, quote, start = '', '', 0
        here = []

        def finish_word() -> None:
            nonlocal word
            if word:
                words.append(word)
                raws.append(s[start:i])
                word = ''

        def finish_command() -> None:
            self._words(words, raws)
            words.clear()
            raws.clear()

        while i < len(s):
            c = s[i]
            if not word:
                start = i
            if c == '\\' and i + 1 < len(s):
                if s[i + 1] != '\n':
                    word += '~'
                i += 2
                continue
            if c == '"':
                quote = '' if quote else c
                word += '~'
            elif s.startswith("$'", i) and not quote:
                word += '~'
                i = self._quote(i + 1, "'", ansi=True)
                continue
            elif (c == "'" and not quote) or c == '`':
                word += '~'
                i = self._quote(i, c)
                continue
            elif s.startswith('${', i):
                end = self._end(i + 2, '}', quote)
                if end < len(s):
                    self._param(i, end, bool(quote))
                word += '~'
                i = end + 1
                continue
            elif s.startswith('$(', i):
                word += '~'
                i = self._command_end(i)
                continue
            elif s.startswith('$$', i):
                word += '~'
                i += 2
                continue
            elif not quote and c == '#' and not word:
                end = s.find('\n', i)
                i = end if end >= 0 else len(s)
                continue
            elif not quote and s.startswith('((', i):
                finish_command()
                word = ''
                i = self._end(i + 2, ')', arithmetic=True) + 2
                continue
            elif not quote and s.startswith('<<<', i):
                word += '~'
                i += 3
                continue
            elif not quote and s.startswith('<<', i):
                spec = self._here_start(i)
                if spec is None:
                    # An unknown delimiter might make the remainder data, not code.
                    break
                i, delimiter, tabs, quoted = spec
                here.append((delimiter, tabs, quoted))
                continue
            elif not quote and c in ' \t\n;|&()<>':
                finish_word()
                if c in '\n;|&()':
                    finish_command()
                if c == '\n' and here:
                    for delimiter, tabs, quoted in here:
                        i = self._here_end(i + 1, delimiter, tabs, quoted, collect=True)
                    here.clear()
            else:
                word += c
            i += 1
        finish_word()
        finish_command()


def scan_shell(path: str, text: str) -> List[Read]:
    script = _Script(text.replace('\r\n', '\n'), path)
    script.scan()
    return [r for r in script.reads if r.name not in script.assigned and r.name not in _AMBIENT]
