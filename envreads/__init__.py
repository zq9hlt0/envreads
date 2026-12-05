"""envreads: compare the environment variables code reads with the files that document them."""

from .model import Finding, Read, Report, Doc
from .scan import scan_reads
from .docs import scan_docs
from .check import check, run

__all__ = ["Finding", "Read", "Doc", "Report", "scan_reads", "scan_docs", "check", "run"]
__version__ = "0.1.0"
