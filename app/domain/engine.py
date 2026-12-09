from collections import Counter

from .capability import Request, match


ROUTE = {"direct": 0, "turned_axes": 1, "approved_alternate": 2}


def active_minutes(records, window, minute):
    consumed = Counter()
    for row in records:
        if row.get("kind") != "hold" or row.get("state") != "held" or row.get("window") != window:
            continue
        start, expiry, minutes, vendor = (row.get(field) for field in ("start", "expires", "minutes", "vendor"))
        if any(type(value) is not int for value in (start, expiry, minutes)) or minutes < 0 or not isinstance(vendor, str):
            continue
        if start <= minute < expiry:
            consumed[vendor] += minutes
    return consumed


def evaluate(query, records, policy, context):
    request = Request.parse(query)
    consumed = active_minutes(records, request.window, request.minute)
    excluded = Counter()
    options = []
    for row in records:
        if row.get("kind") != "vendor":
            continue
        try:
            option, reason = match(row, request, policy)
        except ValueError:
            excluded["invalid_vendor"] += 1
            continue
        if reason:
            excluded[reason] += 1
            continue
        free = max(0, option["gross_minutes"] - consumed[option["id"]])
        if free < option["required_minutes"]:
            excluded["quote_capacity"] += 1
            continue
        options.append({**option, "available_minutes": free, "remaining_after": free - option["required_minutes"]})
    options.sort(key=lambda item: (ROUTE[item["route"]], item["required_minutes"],
                                   -item["tolerance_margin_um"], -item["remaining_after"], item["id"]))
    return {"items": options[:10], "excluded": dict(sorted(excluded.items())), "window": request.window}


# Coverage aggregation is a sibling read model over the same matching and
# lock accounting.  Re-exported here so ``from app.domain.engine import
# coverage_summary`` works; the import stays at the bottom to avoid the
# coverage <-> engine import cycle.
from .coverage import WINDOW_MINUTES, coverage, coverage_summary  # noqa: E402
