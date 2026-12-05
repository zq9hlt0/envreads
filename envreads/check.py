from __future__ import annotations

import os
from collections import defaultdict
from typing import Dict, List, Optional, Sequence

from .docs import is_dotenv_doc, scan_docs
from .model import Doc, Finding, Read, Report
from .scan import DEFAULT_EXCLUDES, scan_reads

KINDS = ("undocumented", "unused", "required-commented", "required-empty", "default-mismatch")


def check(reads: Sequence[Read], docs: Sequence[Doc], ignore: Sequence[str] = ()) -> List[Finding]:
    ignored = set(ignore)
    findings: List[Finding] = []
    doc_names = {d.name for d in docs}
    dotenv: Dict[str, List[Doc]] = defaultdict(list)
    for d in docs:
        if is_dotenv_doc(os.path.basename(d.path)):
            dotenv[d.name].append(d)

    literal = [r for r in reads if r.name is not None]
    read_names = {r.name for r in literal}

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
            elif all((e.value or "") == "" for e in active):
                e = active[0]
                findings.append(Finding(
                    "required-empty", r.name,
                    "read with no fallback at %s:%d, but %s gives it an empty value" % (r.path, r.line, e.path),
                    e.path, e.line))
        if r.has_default and r.default not in (None, ""):
            for e in entries:
                if e.value not in (None, "") and e.value != r.default:
                    findings.append(Finding(
                        "default-mismatch", r.name,
                        "code default %r at %s:%d, %s shows %r" % (r.default, r.path, r.line, e.path, e.value),
                        e.path, e.line))
                    break

    findings.sort(key=lambda f: (KINDS.index(f.kind), f.name, f.path, f.line))
    # drop exact duplicates
    out, keys = [], set()
    for f in findings:
        k = (f.kind, f.name, f.detail)
        if k not in keys:
            keys.add(k)
            out.append(f)
    return out


def run(root: str, excludes: Sequence[str] = DEFAULT_EXCLUDES, ignore: Sequence[str] = ()) -> Report:
    skipped: List[str] = []
    reads, count = scan_reads(root, excludes, skipped)
    docs, files = scan_docs(root, excludes)
    report = Report(reads=[r for r in reads if r.name is not None],
                    docs=list(docs), dynamic=[r for r in reads if r.name is None],
                    files_scanned=count, doc_files=files, skipped=skipped)
    report.findings = check(reads, docs, ignore)
    return report
