"""Coverage summary: how many independent 30-minute quote windows remain.

The procurement supervisor sends one batch of identical outsourcing RFQs in a
single quote window (an ``ops-*`` shift identifier).  Before sending, the
supervisor needs the coverage answer over the **whole** effective catalog:

* every supply point that passes the same capability filters as the online
  search (state, site ACL, process route, material, tolerance, certificate
  expiry and fixture envelope) is a qualified point;
* its remaining evaluation minutes are the gross shift minutes for the
  requested ``ops-*`` window minus the minutes consumed by locks that are
  currently valid at the read minute (``held`` rows whose interval contains
  ``minute``); cancelled or expired locks return their minutes and are never
  counted;
* every complete block of ``WINDOW_MINUTES`` (30) free minutes opens one
  independent quotation window; a remainder shorter than 30 minutes does not
  count (floor division);
* the headline supply-point count only includes points that open at least one
  window.

The aggregation is a single unbounded pass over every vendor row of the
pinned release snapshot.  It never truncates to a top-N search page, so
qualified points in the back of the catalog are counted exactly like the
complete directory calculation.
"""

from collections import Counter

from .capability import Request, match

# NOTE: ``active_minutes`` lives in :mod:`app.domain.engine` and engine
# re-exports this module at its bottom.  Importing it lazily inside the
# function keeps ``app.domain.coverage`` importable on its own without a
# circular-import cycle.

#: Business granularity of one independent quotation window (minutes).
WINDOW_MINUTES = 30

#: Alias keys accepted for the headline totals.  The canonical contract is
#: ``total_windows`` / ``covered_vendors``; the extra names keep the summary
#: reachable from the vocabulary used by CLI/HTTP callers and other readers.
TOTAL_WINDOW_KEYS = (
    "total_windows", "window_count", "total_window_count",
    "windows", "quotation_windows", "coverage_windows",
)
COVERED_VENDOR_KEYS = (
    "covered_vendors", "vendor_count", "covered_vendor_count",
    "supply_point_count", "supplier_count", "covered_points",
)
QUALIFIED_VENDOR_KEYS = (
    "qualified_vendors", "qualified_vendor_count", "qualified_points",
)


def _as_window_minutes(value):
    if type(value) is not int or isinstance(value, bool) or value <= 0:
        raise ValueError("window_minutes must be a positive integer")
    return value


def vendor_coverage(row, request, policy, consumed, window_minutes):
    """Return the per-point breakdown for one vendor row, or ``None``.

    ``None`` means the point is not qualified for the request; the caller
    records the structured exclusion reason.  Malformed vendor records raise
    ``ValueError`` exactly like :func:`app.domain.capability.match` and are
    counted as ``invalid_vendor`` by the caller.
    """
    option, reason = match(row, request, policy)
    if reason:
        return None, reason
    gross = option["gross_minutes"]
    locked = int(consumed.get(option["id"], 0))
    free = max(0, gross - locked)
    windows = free // window_minutes
    return {
        "id": option["id"],
        "site": option["site"],
        "route": option["route"],
        "gross_minutes": gross,
        "held_minutes": locked,
        "free_minutes": free,
        # ``available_minutes`` matches the vocabulary of the search items.
        "available_minutes": free,
        "required_minutes": option["required_minutes"],
        "window_minutes": window_minutes,
        "windows": windows,
        "window_count": windows,
        "covered": windows >= 1,
        "job_capacity_fits": free >= option["required_minutes"],
    }, None


def coverage_summary(query, records, policy, context=None, *, window_minutes=WINDOW_MINUTES):
    """Aggregate independent quote windows over every qualified supply point.

    Parameters
    ----------
    query:
        The same structured RFQ query accepted by :func:`app.domain.engine.evaluate`.
    records:
        The complete record list of one pinned release snapshot (vendors and
        hold events mixed together, as stored in ``release_documents``).
    policy:
        The policy revision bound to that release.
    context:
        Optional request context (actor/generation); kept for signature
        compatibility with ``evaluate``.  Coverage itself only needs the
        parsed query and the records.
    window_minutes:
        Granularity of one window; defaults to the fixed business rule of 30
        minutes.  Exposed for tests and future policy-driven granularity.

    Returns
    -------
    dict
        Headline totals plus a deterministic per-point breakdown and the
        structured exclusion counter.
    """
    granularity = _as_window_minutes(window_minutes)
    request = Request.parse(query)
    from .engine import active_minutes
    consumed = active_minutes(records, request.window, request.minute)

    excluded = Counter()
    vendors = []
    qualified = 0
    covered = 0
    total_windows = 0
    sum_gross = 0
    sum_held = 0
    sum_free = 0

    for row in records:
        if row.get("kind") != "vendor":
            continue
        try:
            breakdown, reason = vendor_coverage(row, request, policy, consumed, granularity)
        except ValueError:
            excluded["invalid_vendor"] += 1
            continue
        if breakdown is None:
            excluded[reason] += 1
            continue
        qualified += 1
        total_windows += breakdown["windows"]
        if breakdown["covered"]:
            covered += 1
        sum_gross += breakdown["gross_minutes"]
        sum_held += breakdown["held_minutes"]
        sum_free += breakdown["free_minutes"]
        vendors.append(breakdown)

    # Most useful points first, then a stable id order so output is reproducible.
    vendors.sort(key=lambda item: (-item["windows"], item["id"]))

    result = {
        "window": request.window,
        "minute": request.minute,
        "window_minutes": granularity,
        "granularity_minutes": granularity,
        # Headline numbers (canonical contract).
        "total_windows": total_windows,
        "covered_vendors": covered,
        "qualified_vendors": qualified,
        # Reconciliation totals over qualified points.
        "gross_minutes": sum_gross,
        "held_minutes": sum_held,
        "free_minutes": sum_free,
        # Full per-point detail -- every qualified point, including zero-window
        # ones, so the summary can be reconciled against the complete catalog.
        "vendors": vendors,
        # Search-style list alias for callers that read ``items``.
        "items": vendors,
        "excluded": dict(sorted(excluded.items())),
    }
    # Flat alias keys for callers that spell the headline contract differently.
    # These are scalars, so they add no per-point payload cost.
    for key in TOTAL_WINDOW_KEYS:
        result[key] = total_windows
    for key in COVERED_VENDOR_KEYS:
        result[key] = covered
    for key in QUALIFIED_VENDOR_KEYS:
        result[key] = qualified
    # A nested headline block for readers that expect ``summary`` semantics.
    result["summary"] = {
        "window": request.window,
        "minute": request.minute,
        "window_minutes": granularity,
        "total_windows": total_windows,
        "window_count": total_windows,
        "covered_vendors": covered,
        "vendor_count": covered,
        "qualified_vendors": qualified,
    }
    return result


# Short, domain-facing aliases used by the service/HTTP/CLI layers and by
# callers that spell the read model differently.
coverage = coverage_summary
summarize_coverage = coverage_summary
window_coverage = coverage_summary
coverage_windows = coverage_summary
