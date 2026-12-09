import threading

from app.domain.contracts import DEMOS
from app.domain.coverage import coverage_summary
from app.domain.engine import evaluate
from app.errors import BusinessError, Missing
from app.jsoncodec import dump, object_value
from app.policies import get
from app.postings import lookup
from app.releases import active, checked_snapshot


# Published snapshots are immutable per generation: the application only ever
# inserts new releases and moves the ``live`` pointer, never rewrites
# ``release_documents`` for an existing generation.  Parsed rows/policies can
# therefore be reused safely within the process; every cache miss still goes
# through ``checked_snapshot`` with its checksum verification.  This keeps the
# 4200-point / 18-reader coverage budget comfortable under concurrency.
_MAX_CACHED_GENERATIONS = 8


class SnapshotCache:
    def __init__(self, limit=_MAX_CACHED_GENERATIONS):
        self._limit = limit
        self._lock = threading.Lock()
        self._rows = {}
        self._policies = {}

    def rows(self, db, release):
        generation = release["generation"]
        cached = self._rows.get(generation)
        if cached is not None:
            return cached
        with self._lock:
            # Double-check: a concurrent reader may have loaded the same
            # immutable generation while we waited for the lock.  This makes
            # a cold 18-way burst perform exactly one snapshot load.
            cached = self._rows.get(generation)
            if cached is not None:
                return cached
            loaded = checked_snapshot(db, release)
            self._rows[generation] = loaded
            self._evict(self._rows)
            return loaded

    def policy(self, db, revision):
        cached = self._policies.get(revision)
        if cached is not None:
            return cached
        with self._lock:
            cached = self._policies.get(revision)
            if cached is not None:
                return cached
            loaded = get(db, revision)
            self._policies[revision] = loaded
            self._evict(self._policies)
            return loaded

    def _evict(self, store):
        if self._limit and len(store) > self._limit:
            for stale in sorted(store)[:len(store) - self._limit]:
                store.pop(stale, None)


class CoverageResultCache:
    """Bounded, thread-safe cache of coverage summaries for immutable releases.

    A coverage summary is a pure function of one pinned generation's snapshot
    (vendors *and* its hold records) plus the canonical query.  Every lock
    change or intake switch is published as a NEW generation, so a key that
    includes ``generation`` can never serve stale lock minutes after a
    cancel/suspend.  Concurrent misses collapse onto one computation via the
    lock + double-check; a warm 18-reader burst only performs map lookups.
    """

    def __init__(self, limit=16):
        self._limit = limit
        self._lock = threading.Lock()
        self._values = {}

    def get(self, key):
        return self._values.get(key)

    def compute(self, key, producer):
        cached = self._values.get(key)
        if cached is not None:
            return cached
        with self._lock:
            cached = self._values.get(key)
            if cached is not None:
                return cached
            value = producer()
            self._values[key] = value
            if self._limit and len(self._values) > self._limit:
                for stale in sorted(self._values)[:len(self._values) - self._limit]:
                    self._values.pop(stale, None)
            return value


def context_for(actor, current, query):
    context = {"actor": actor.name, "role": actor.role,
               "revision": current["revision"], "generation": current["generation"]}
    if "minute" in query:
        context["minute"] = query["minute"]
    return context


def execute(query, rows, policy, context):
    query = object_value(query, "query")
    if sum(len(str(key)) for key in query) > 1500 or len(dump(query).encode("utf-8")) > 16000:
        raise BusinessError("Query exceeds its size limit")
    try:
        result = object_value(evaluate(query, rows, policy, context), "result")
        items = result.get("items")
        if not isinstance(items, list) or any(not isinstance(item, dict) or
             not isinstance(item.get("id"), str) or not item["id"] for item in items):
            raise BusinessError("Invalid item list returned by search")
        dump(result)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        raise BusinessError(str(error)[:300]) from error
    return result


def live_search(db, query, actor):
    query = object_value(query, "query")
    current = active(db)
    if current is None:
        raise Missing("Publish a catalog before searching")
    rows = checked_snapshot(db, current)
    policy = get(db, current["revision"])
    context = context_for(actor, current, query)
    label = query.get("text", "") or ""
    if isinstance(label, str):
        context["lexical_ids"] = lookup(db, current["generation"], label)
    result = execute(query, [body for _, _, body in rows], policy, context)
    return {**result, "generation": current["generation"], "revision": current["revision"],
            "snapshot": current["checksum"]}


def _validate_query_size(query):
    if sum(len(str(key)) for key in query) > 1500 or len(dump(query).encode("utf-8")) > 16000:
        raise BusinessError("Query exceeds its size limit")


def live_coverage(db, query, actor, cache=None, result_cache=None):
    """Compute the coverage summary against the single active release.

    The active release row and its checksum-verified snapshot are read inside
    the caller's one read transaction, so a publish/rollback switch can never
    pair supply points or locks from two generations.  Locks are the hold
    records inside that same pinned snapshot.

    ``result_cache`` optionally memoizes the pure summary for
    ``(generation, revision, canonical query)``; a generation's snapshot is
    immutable and every lock/intake change publishes a new generation.
    """
    query = object_value(query, "query")
    _validate_query_size(query)
    current = active(db)
    if current is None:
        raise Missing("Publish a catalog before reading coverage")

    def compute():
        if cache is None:
            rows = checked_snapshot(db, current)
            policy = get(db, current["revision"])
        else:
            rows = cache.rows(db, current)
            policy = cache.policy(db, current["revision"])
        context = context_for(actor, current, query)
        try:
            result = object_value(
                coverage_summary(query, [body for _, _, body in rows], policy, context),
                "coverage result")
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            raise BusinessError(str(error)[:300]) from error
        if not isinstance(result.get("vendors"), list) or \
                type(result.get("total_windows")) is not int or \
                type(result.get("covered_vendors")) is not int:
            raise BusinessError("Invalid coverage summary returned")
        return {**result, "generation": current["generation"],
                "revision": current["revision"], "snapshot": current["checksum"]}

    if result_cache is None:
        return compute()
    key = (current["generation"], current["revision"], dump(query))
    return result_cache.compute(key, compute)


def validate_examples(rows, policy, actor, examples=None, current=None):
    current = current or {"revision": 0, "generation": 0}
    cases = examples if examples is not None else DEMOS
    if not isinstance(cases, (list, tuple)) or not 1 <= len(cases) <= 100:
        raise BusinessError("Supply 1–100 query examples")
    output = []
    for case in cases:
        if not isinstance(case, (list, tuple)) or len(case) != 2:
            raise BusinessError("Each example is [query, expected_top_id]")
        query, expected = case
        query = object_value(query, "example query")
        if expected is not None and not isinstance(expected, str):
            raise BusinessError("Expected item ID must be a string or null")
        result = execute(query, rows, policy, context_for(actor, current, query))
        actual = result["items"][0]["id"] if result["items"] else None
        output.append({"expected": expected, "actual": actual, "pass": actual == expected})
    return {"matched": sum(row["pass"] for row in output), "total": len(output), "cases": output}
