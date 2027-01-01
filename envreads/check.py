from __future__ import annotations

import gc
import os
import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Iterator

from .compose import is_compose_file
from .docs import is_dotenv_doc, scan_docs
from .model import Doc, Finding, Read, Report
from .scan import DEFAULT_EXCLUDES, scan_reads
from .settings import resolve_names

KINDS = ("undocumented", "unused", "required-commented", "required-empty", "default-mismatch")


def _natural(text: str) -> list:
    """Sort key that puts file.yml:9 before file.yml:15."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def check(reads: Sequence[Read], docs: Sequence[Doc], ignore: Sequence[str] = ()) -> List[Finding]:
    ignored = set(ignore)
    findings: List[Finding] = []
    doc_names = {d.name for d in docs}
    dotenv: Dict[str, List[Doc]] = defaultdict(list)
    for d in docs:
        if is_dotenv_doc(os.path.basename(d.path)):
            dotenv[d.name].append(d)

    literal = [r for r in reads if r.name is not None and not r.discarded]
    read_names = {r.name for r in reads if r.name is not None}

    # Compose itself reads these from .env, so listing them is not leftover config.
    if any(is_compose_file(os.path.basename(r.path)) for r in reads):
        read_names.update(n for n in dotenv if n.startswith("COMPOSE_"))

    seen = set()
    for r in literal:
        if r.name in ignored:
            continue
        if r.name not in doc_names and r.name not in seen:
            seen.add(r.name)
            findings.append(Finding("undocumented", r.name, "read by the code, named in no documenting file", r.path, r.line))

    for name, entries in sorted(dotenv.items()):
        if name in ignored or name in read_names:
            continue
        e = entries[0]
        findings.append(Finding("unused", name, "listed in %s, never read by the code" % e.path, e.path, e.line))

    for r in literal:
        if r.name in ignored or r.name not in dotenv:
            continue
        entries = dotenv[r.name]
        active = [e for e in entries if not e.commented]
        if r.required:
            if not active:
                e = entries[0]
                findings.append(Finding(
                    "required-commented", r.name,
                    "read with no fallback at %s:%d, but %s only lists it commented out, so a copy of the file leaves it unset" % (r.path, r.line, e.path),
                    e.path, e.line))
            elif not r.accepts_empty and all((e.value or "") == "" for e in active):
                e = active[0]
                findings.append(Finding(
                    "required-empty", r.name,
                    "read with no fallback at %s:%d, but %s gives it an empty value" % (r.path, r.line, e.path),
                    e.path, e.line))
        if r.has_default and r.default not in (None, ""):
            for e in entries:
                if e.value not in (None, "") and not _same(e.value, r.default, r.number):
                    findings.append(Finding(
                        "default-mismatch", r.name,
                        "default %r at %s:%d, %s shows %r" % (r.default, r.path, r.line, e.path, e.value),
                        e.path, e.line))
                    break

    findings.sort(key=lambda f: (KINDS.index(f.kind), f.name, f.path, f.line, _natural(f.detail)))
    return _merge_repeats(findings)


def _same(value: str, default: Optional[str], number: bool) -> bool:
    if value == default:
        return True
    if not number:
        return False
    try:
        return float(value) == float(default)  # type: ignore[arg-type]
    except ValueError:
        return False


def _merge_repeats(findings: Sequence[Finding]) -> List[Finding]:
    """One finding per problem: many reads of the same variable are counted, not listed."""
    groups: Dict[tuple, List[Finding]] = {}
    for f in findings:
        # the read location is the only part of the detail that differs between repeats
        problem = re.sub(r" at .*?:\d+, ", " at ?, ", f.detail)
        groups.setdefault((f.kind, f.name, f.path, f.line, problem), []).append(f)
    out = []
    for group in groups.values():
        first = group[0]
        extra = len({f.detail for f in group}) - 1
        if extra:
            first = replace(first, detail="%s (and %d more read%s)" % (first.detail, extra, "s" if extra > 1 else ""))
        out.append(first)
    return out


@contextmanager
def _no_cycle_collection() -> Iterator[None]:
    """Every parsed file is kept until the end, so the cycle collector would only
    rescan a growing pile of syntax trees. On a large project that was most of
    the run time."""
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def run(root: str, excludes: Sequence[str] = DEFAULT_EXCLUDES, ignore: Sequence[str] = ()) -> Report:
    skipped: List[str] = []
    with _no_cycle_collection():
        reads, count = scan_reads(root, excludes, skipped)
    docs, files = scan_docs(root, excludes)
    reads = resolve_names(reads, [d.name for d in docs])
    report = Report(reads=[r for r in reads if r.name is not None and not r.discarded],
                    docs=list(docs), dynamic=[r for r in reads if r.name is None],
                    files_scanned=count, doc_files=files, skipped=skipped)
    report.findings = check(reads, docs, ignore)
    return report
