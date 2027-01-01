from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class Read:
    """One place where code reads an environment variable.

    name is None for a read whose name is not a string literal (a dynamic read).
    required is True when the read fails or yields nothing if the variable is
    unset: os.environ["X"], process.env.X is not required (it is undefined).
    default is the literal default text when the code passes one.
    """

    name: Optional[str]
    path: str
    line: int
    required: bool
    default: Optional[str] = None
    has_default: bool = False
    # pydantic settings only; settled against the documented names before checking
    any_case: bool = False
    choices: Tuple[str, ...] = ()
    nested: Optional[str] = None
    number: bool = False  # the default is a number, so 30 and 30.0 agree
    accepts_empty: bool = False  # shell ${X?}: unset is an error, empty is allowed
    # the code names it but throws the value away: enough to keep a dotenv entry,
    # not to ask for one
    discarded: bool = False


@dataclass(frozen=True)
class Doc:
    """One variable named in a documenting file."""

    name: str
    path: str
    line: int
    value: Optional[str]  # None when the file gives no value at all
    commented: bool = False  # written as "# NAME=value": an optional example


@dataclass(frozen=True)
class Finding:
    kind: str  # undocumented | unused | required-empty | default-mismatch
    name: str
    detail: str
    path: str
    line: int


@dataclass
class Report:
    reads: List[Read] = field(default_factory=list)
    docs: List[Doc] = field(default_factory=list)
    findings: List[Finding] = field(default_factory=list)
    dynamic: List[Read] = field(default_factory=list)
    files_scanned: int = 0
    doc_files: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)  # code files that could not be parsed
