"""Coverage summary entry point.

The window accounting lives in :mod:`app.domain.coverage` (pure over the
pinned record list) and the version-pinned read path lives in
:func:`app.search.live_coverage`.  This module re-exports both so callers can
use either ``app.domain.coverage`` or ``app.coverage`` as the import surface.
"""

from app.domain.coverage import (
    WINDOW_MINUTES,
    coverage,
    coverage_summary,
    coverage_windows,
    summarize_coverage,
    vendor_coverage,
    window_coverage,
)
from app.search import CoverageResultCache, SnapshotCache, live_coverage

__all__ = [
    "WINDOW_MINUTES",
    "coverage",
    "coverage_summary",
    "coverage_windows",
    "summarize_coverage",
    "vendor_coverage",
    "window_coverage",
    "CoverageResultCache",
    "SnapshotCache",
    "live_coverage",
]
