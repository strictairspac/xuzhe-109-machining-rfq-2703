from hashlib import sha256
import json
import re

from .capability import Request, integer
from .engine import evaluate


REF = re.compile(r"[a-zA-Z0-9_-]{1,40}")


def token(actor, reference):
    value = json.dumps([actor, reference], ensure_ascii=False).encode()
    return "hold-" + sha256(value).hexdigest()[:36]


def hold(payload, records, policy, context):
    request = payload.get("request")
    vendor = payload.get("vendor")
    reference = payload.get("rfq")
    if not isinstance(reference, str) or not REF.fullmatch(reference) or not isinstance(request, dict):
        raise ValueError("RFQ ID and matching request are required")
    actor = context["actor"]
    key = token(actor, reference)
    prior = next((row for row in records if row["id"] == key), None)
    if prior is not None:
        if prior["request"] != request or vendor != prior["vendor"]:
            raise ValueError("RFQ ID already fixed to another job or vendor")
        return {"response": {"hold": key, "state": prior["state"], "expires": prior["expires"], "reused": True}}
    parsed = Request.parse(request)
    latest = max((row["start"] for row in records if row.get("kind") == "hold" and row.get("window") == parsed.window
                  and type(row.get("start")) is int), default=0)
    if parsed.minute < latest:
        raise ValueError("quote hold clock moved backwards")
    rated = evaluate(request, records, policy, context)["items"]
    match = next((row for row in rated if row["id"] == vendor), None)
    if match is None:
        raise ValueError("vendor no longer meets quote requirements or has no capacity")
    duration = integer(policy["hold_for_minutes"], "hold duration", 1, 1440)
    expiry = parsed.minute + duration
    saved = {"id": key, "kind": "hold", "state": "held", "actor": actor, "vendor": vendor,
             "request": request, "window": parsed.window, "start": parsed.minute,
             "expires": expiry, "minutes": match["required_minutes"], "as_of_generation": context["generation"]}
    return {"changes": [saved], "response": {"hold": key, "vendor": vendor, "expires": expiry,
                                              "minutes": saved["minutes"], "state": "held"}}


def apply(command, payload, records, policy, context):
    if command == "hold_quote_window":
        return hold(payload, records, policy, context)
    if command == "cancel_quote_hold":
        target = next((row for row in records if row["id"] == payload.get("hold") and row.get("kind") == "hold"), None)
        if target is None or target["actor"] != context["actor"]:
            raise ValueError("quote hold unavailable")
        return {"changes": [] if target["state"] == "cancelled" else [{**target, "state": "cancelled"}],
                "response": {"hold": target["id"], "state": "cancelled"}}
    if command not in ("suspend_intake", "resume_intake"):
        raise ValueError("unknown RFQ operation")
    vendor = next((row for row in records if row.get("kind") == "vendor" and row["id"] == payload.get("id")), None)
    if vendor is None:
        raise ValueError("unknown supplier")
    sequence = integer(payload.get("sequence"), "source sequence", 1, 10000000)
    if sequence <= vendor["sequence"]:
        raise ValueError("supplier update must use a newer source sequence")
    state = "suspended" if command == "suspend_intake" else "quoting"
    newer = {**vendor, "state": state, "sequence": sequence}
    return {"changes": [newer], "response": {"id": newer["id"], "state": state, "sequence": sequence}}
