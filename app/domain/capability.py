from dataclasses import dataclass
from itertools import permutations
import re


WINDOW = re.compile(r"ops-[0-9]{2,5}")
IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]{0,35}")


def integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {name}")
    return value


def names(values, field):
    if not isinstance(values, list) or len(values) > 12 or any(not isinstance(value, str) or not IDENTIFIER.fullmatch(value) for value in values):
        raise ValueError(f"invalid {field}")
    return frozenset(values)


def box(value):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError("dimensions must list three integer lengths")
    return tuple(integer(side, "dimension", 1, 5000) for side in value)


@dataclass(frozen=True)
class Request:
    process: str
    material: str
    size: tuple
    tolerance: int
    quantity: int
    certs: frozenset
    alternate: bool
    axes_locked: bool
    window: str
    minute: int

    @classmethod
    def parse(cls, query):
        meta = [query.get(key) for key in ("process", "material")]
        if any(not isinstance(key, str) or not IDENTIFIER.fullmatch(key) for key in meta):
            raise ValueError("specify process and material identifiers")
        alternate, axes_locked = query.get("allow_alternatives", False), query.get("axis_locked", False)
        if type(alternate) is not bool or type(axes_locked) is not bool:
            raise ValueError("routing choices must be booleans")
        window = query.get("window")
        if not isinstance(window, str) or not WINDOW.fullmatch(window):
            raise ValueError("invalid quote window")
        return cls(*meta, box(query.get("dimensions_mm")), integer(query.get("tolerance_um"), "tolerance", 1, 9000),
                   integer(query.get("quantity"), "quantity", 1, 10000), names(query.get("certificates", []), "certificates"),
                   alternate, axes_locked, window, integer(query.get("minute"), "minute", 0, 10000000))


def orientation(size, envelope, rotatable):
    # The selection key prefers the unturned ordering ``(0, 1, 2)`` whenever it
    # is viable (its first key component ``axis != (0, 1, 2)`` is False, which
    # beats every turned ordering).  Check that common case with three
    # comparisons instead of enumerating all six permutations; the slower
    # exhaustive branch below keeps the exact clearance/tie-break rule for
    # shops that only fit after rotating the blank.
    if all(value <= maximum for value, maximum in zip(size, envelope)):
        return (0, 1, 2)
    orderings = permutations(range(3)) if rotatable else [(0, 1, 2)]
    viable = []
    for axis in orderings:
        mapped = tuple(size[index] for index in axis)
        if all(value <= maximum for value, maximum in zip(mapped, envelope)):
            working_clearance = min(maximum - value for value, maximum in zip(mapped, envelope))
            viable.append((axis != (0, 1, 2), -working_clearance, axis))
    return min(viable)[-1] if viable else None


def match(row, request, policy):
    if row.get("state") != "quoting" or row.get("id") in policy["disabled_vendors"]:
        return None, "not_quoting"
    if row.get("site") not in policy["sites"]:
        return None, "site_disabled"
    is_alternate = row.get("process") != request.process
    if is_alternate and (not request.alternate or row.get("process") not in policy["alternate_processes"].get(request.process, [])):
        return None, "unsupported_process"
    if request.material not in names(row.get("materials"), "vendor materials"):
        return None, "unsupported_material"
    achievable = integer(row.get("tolerance_um"), "vendor tolerance", 1, 9000)
    if achievable > request.tolerance:
        return None, "tolerance_shortfall"
    certs = row.get("certificates")
    if not isinstance(certs, dict) or any(type(value) is not int for value in certs.values()):
        raise ValueError("malformed certificate expiry")
    if any(certs.get(cert, -1) <= request.minute for cert in request.certs):
        return None, "expired_certificate"
    axis = orientation(request.size, box(row.get("capacity")), not request.axes_locked and row.get("rotatable") is True)
    if axis is None:
        return None, "fixture_limit"
    available = row.get("days")
    if not isinstance(available, dict):
        raise ValueError("malformed vendor shift")
    gross = integer(available.get(request.window, 0), "shift minutes", 0, 1440)
    setup = integer(row.get("setup"), "fixture minutes", 1, 500)
    flow = integer(row.get("units_per_minute"), "fixture rate", 1, 100)
    return {"id": row["id"], "site": row["site"], "orientation": list(axis), "gross_minutes": gross,
            "required_minutes": setup + -(-request.quantity // flow),
            "route": "approved_alternate" if is_alternate else "direct" if axis == (0, 1, 2) else "turned_axes",
            "tolerance_margin_um": request.tolerance - achievable, "verified_certs": sorted(request.certs)}, None
