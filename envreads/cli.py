from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from . import __version__
from .check import KINDS, run
from .scan import DEFAULT_EXCLUDES
from .write import WriteError, append, suggest, target_file


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="envreads",
        description="Compare the environment variables your code reads with the files that document them.",
    )
    p.add_argument("path", nargs="?", default=".", help="project directory (default: .)")
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.add_argument("--ignore", action="append", default=[], metavar="NAME", help="skip a variable (repeatable)")
    p.add_argument("--exclude", action="append", default=[], metavar="DIR", help="skip a directory name (repeatable)")
    p.add_argument("--only", action="append", choices=KINDS, default=[], help="report only these kinds (repeatable)")
    p.add_argument("--no-fail", action="store_true", help="exit 0 even when findings exist")
    add = p.add_mutually_exclusive_group()
    add.add_argument("--suggest", action="store_true",
                     help="print example-file lines for undocumented variables; writes nothing")
    add.add_argument("--write", action="store_true",
                     help="append those lines to the example dotenv file, then check again")
    p.add_argument("--to", metavar="FILE",
                   help="example file for --write, relative to path (default: the one at its root, or .env.example)")
    p.add_argument("--version", action="version", version="envreads " + __version__)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if (args.suggest or args.write) and args.format == "json":
        parser.error("--suggest and --write print text; drop --format json")
    if args.to and not args.write:
        parser.error("--to only applies to --write")
    excludes = tuple(DEFAULT_EXCLUDES) + tuple(args.exclude)
    report = run(args.path, excludes, args.ignore)
    if args.suggest or args.write:
        block, added, skipped = suggest(report)
        if skipped:
            print("not added, check by hand: " + ", ".join(skipped), file=sys.stderr)
        if args.suggest:
            sys.stdout.write(block)
            return 0
        if added:
            try:
                target = target_file(args.path, args.to)
                append(args.path, target, block)
            except (WriteError, OSError) as error:
                print("envreads: %s" % error, file=sys.stderr)
                return 2
            print("added %d variable(s) to %s" % (len(added), target))
            report = run(args.path, excludes, args.ignore)
        else:
            print("nothing to add")
    findings = [f for f in report.findings if not args.only or f.kind in args.only]
    if args.format == "json":
        json.dump({
            "files_scanned": report.files_scanned,
            "doc_files": report.doc_files,
            "dynamic_reads": [{"path": r.path, "line": r.line} for r in report.dynamic],
            "skipped": report.skipped,
            "findings": [f.__dict__ for f in findings],
        }, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        for f in findings:
            print("%s:%d: %s %s: %s" % (f.path, f.line, f.kind, f.name, f.detail))
        print("%d finding(s); %d code files, %d doc files, %d dynamic read(s) not checked"
              % (len(findings), report.files_scanned, len(report.doc_files), len(report.dynamic)))
        for s in report.skipped:
            print("could not parse: " + s)
    return 1 if findings and not args.no_fail else 0


if __name__ == "__main__":
    sys.exit(main())
