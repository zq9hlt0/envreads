"""Find environment-variable reads in Rust: std::env, env! and clap's env."""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .model import Read

RUST_EXT = {".rs"}

_TOKEN = re.compile(r"""//|/\*|(?<![\w])(?:[bc]?r(#*)"|[bc]?")|(?<![\w])b?'""")
_CHAR = re.compile(r"(?:\\u\{[0-9a-fA-F_]+\}|\\x[0-9a-fA-F]{2}|\\.|[^\\'\n])'")


def _code(text: str) -> str:
    """text with comments and the contents of strings and chars blanked out."""
    out = list(text)

    def blank(a: int, b: int) -> None:
        out[a:b] = [c if c == "\n" else " " for c in out[a:b]]

    i = 0
    while True:
        m = _TOKEN.search(text, i)
        if m is None:
            return "".join(out)
        token, i = m.group(), m.end()
        if token == "//":
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            blank(m.start(), end)
        elif token == "/*":  # these nest
            depth, end = 1, i
            while depth and end < len(text):
                if text.startswith("*/", end):
                    depth, end = depth - 1, end + 2
                elif text.startswith("/*", end):
                    depth, end = depth + 1, end + 2
                else:
                    end += 1
            blank(m.start(), end)
        elif token.endswith("'"):  # a char, unless it is a lifetime
            char = _CHAR.match(text, i)
            if not char:
                continue
            end = char.end()
            blank(i, end - 1)
        elif "r" in token:  # raw string
            close = '"' + m.group(1)
            at = text.find(close, i)
            at = len(text) if at < 0 else at
            blank(i, at)
            end = at + len(close)
        else:
            end = i
            while end < len(text) and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            blank(i, min(end, len(text)))
            end += 1
        i = end


_STR = r'"((?:[^"\\\n]|\\.)*)"'
_CONST = re.compile(r"\b(?:const|static)\s+([A-Z_][A-Z0-9_]*)\s*:\s*&\s*(?:'static\s+)?str\s*=\s*" + _STR)
# the name is a literal, a constant (possibly through a path), or something else
_ARG = re.compile(r"\s*&?\s*(?:" + _STR + r"|(?:\w+\s*::\s*)*([A-Z_][A-Z0-9_]*))\s*,?\s*\)")
_CALL = re.compile(r"(?<![\w.])(?:(?:std\s*::\s*)?env|dotenvy|dotenv)\s*::\s*var(?:_os)?\s*\(")
_IMPORT = re.compile(r"\buse\s+(?:std\s*::\s*env|dotenvy|dotenv)\s*::\s*(?:var(?:_os)?\b|\{[^}]*\bvar(?:_os)?\b[^}]*\})")
_BARE = re.compile(r"(?<![\w.:])var(?:_os)?\s*\(")
_MACRO = re.compile(r"(?<![\w])(option_)?env!\s*[(\[{]")
_MACRO_ARG = re.compile(r"\s*" + _STR)
_OK = r"(?:\s*\.\s*ok\s*\(\s*\))?"
_REQUIRED = re.compile(r"\s*(?:\?|\.\s*(?:unwrap\s*\(\s*\)|expect\s*\())")
_FALLBACK = re.compile(
    _OK + r"\s*\.\s*(?:unwrap_or\s*\(|unwrap_or_else\s*\(\s*(?:\|\s*\w*\s*\|)?)\s*"
    r"(?:String\s*::\s*from\s*\(\s*" + _STR + r"\s*\)|" + _STR
    + r"(?:\s*\.\s*(?:to_string|to_owned|into)\s*\(\s*\))?)\s*\)")
# Cargo sets these for builds and build scripts; nobody writes them down.
_CARGO = re.compile(r"CARGO(?:_\w+)?|OUT_DIR|RUSTC|RUSTDOC|NUM_JOBS|OPT_LEVEL")
_BUILD_SCRIPT = frozenset({"TARGET", "HOST", "PROFILE", "DEBUG"})

# "cargo:rustc-env=NAME=..." in a build script: the build sets NAME for env!
_BUILD_SETS = re.compile(r"\brustc-env=([A-Za-z_]\w*)=")

_ATTR = re.compile(r"#\[\s*(?:arg|clap)\s*\(")
_ENV_KEY = re.compile(r"(?:^|,)\s*env\b\s*(=\s*)?")
_ENV_VALUE = re.compile(_STR + r"|(?:\w+\s*::\s*)*([A-Z_][A-Z0-9_]*)\b(?!\s*[(!:])")
_CLAP_DEFAULT = re.compile(r"\bdefault_value(?:_t)?\s*=\s*(?:" + _STR + r"|(-?\d[\d_]*(?:\.\d+)?|true|false)(?=\s*(?:[,)]|$)))")
_FIELD = re.compile(r"(?:\s|#\[[^\]]*\])*(?:pub(?:\s*\([^)]*\))?\s+)?(?:r#)?([a-z_]\w*)\s*:(?!:)")


def constants(texts: Sequence[str]) -> Dict[str, Optional[str]]:
    """String constants by name; None where two files give one name two values."""
    found: Dict[str, Optional[str]] = {}
    for text in texts:
        for name, value in _CONST.findall(text):
            found[name] = value if found.get(name, value) == value else None
    return found


def build_variables(texts: Sequence[str]) -> Set[str]:
    """Names that the project's build scripts hand to env! and option_env!."""
    return {name for text in texts for name in _BUILD_SETS.findall(text)}


def _closing(code: str, at: int) -> int:
    """The index of the parenthesis closing a group already open at offset at."""
    depth = 1
    for i in range(at, len(code)):
        if code[i] == "(":
            depth += 1
        elif code[i] == ")":
            depth -= 1
            if not depth:
                return i
    return -1


def scan_rust(path: str, text: str, shared: Optional[Dict[str, Optional[str]]] = None,
              built: Optional[Set[str]] = None) -> List[Read]:
    built = (built or set()) | build_variables([text])
    code = _code(text)
    own = constants([text])
    names = dict(shared or {})
    names.update(own)
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    build_script = path.rsplit("/", 1)[-1] == "build.rs"
    reads: List[Read] = []

    def add(at: int, name: Optional[str], required: bool = False,
            default: Optional[str] = None, number: bool = False) -> None:
        if name is not None and (_CARGO.fullmatch(name) or build_script and name in _BUILD_SCRIPT):
            return
        reads.append(Read(name, path, bisect_right(starts, at), required, default,
                          default is not None, number=number))

    calls = [m for m in _CALL.finditer(code)]
    if _IMPORT.search(code):
        calls += [m for m in _BARE.finditer(code) if not code[:m.start()].rstrip().endswith("fn")]
    for m in calls:
        arg = _ARG.match(text, m.end())
        if not arg:
            add(m.start(), None)
            continue
        literal, const = arg.group(1), arg.group(2)
        name = literal if literal is not None else names.get(const)
        fallback = _FALLBACK.match(text, arg.end())
        if fallback:
            default = fallback.group(1) if fallback.group(1) is not None else fallback.group(2)
            add(m.start(), name, False, default)
        else:
            add(m.start(), name, _REQUIRED.match(code, arg.end()) is not None)

    for m in _MACRO.finditer(code):
        arg = _MACRO_ARG.match(text, m.end())
        if arg and arg.group(1) not in built and not arg.group(1).startswith("VERGEN_"):
            add(m.start(), arg.group(1), not m.group(1))

    for m in _ATTR.finditer(code):
        end = _closing(code, m.end())
        if end < 0:
            continue
        body, masked = text[m.end():end], code[m.end():end]
        key = _ENV_KEY.search(masked)
        if not key:
            continue
        if key.group(1):
            value = _ENV_VALUE.match(body, key.end())
            if not value:
                add(m.start(), None)
                continue
            name = value.group(1) if value.group(1) is not None else names.get(value.group(2))
        else:  # "env" alone: clap derives the name from the field
            after = code.find("]", end)
            field = _FIELD.match(code, after + 1) if after >= 0 else None
            name = field.group(1).upper() if field else None
        default = _CLAP_DEFAULT.search(body)
        if default and default.group(2):
            word = default.group(2)
            add(m.start(), name, False, word.replace("_", ""), word[-1].isdigit())
        else:
            add(m.start(), name, False, default.group(1) if default else None)
    return reads
