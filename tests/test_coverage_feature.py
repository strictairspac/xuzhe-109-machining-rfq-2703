"""Coverage summary contract: 30-minute windows over the whole catalog.

Covers the procurement requirement end to end:

* every qualified supply point is counted (no top-N/back-row loss);
* floor(free_minutes / 30) windows per point, sub-30 remainder discarded;
* only points with at least one window enter the supply-point count;
* active holds subtract minutes inside their validity interval; cancelled or
  expired locks return minutes on the next read;
* suspended (停接) points never count;
* a failed publish leaves the previous generation's complete summary intact,
  and reads never mix two generations;
* 4200 points with 18 concurrent readers stay under 450 ms per computation.
"""

import http.client
import json
import re
import subprocess
import sys
import time
import unittest
import urllib.parse
from copy import deepcopy
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread

from app import coverage as app_coverage
from app import releases
from app.access import Actor
from app.domain.contracts import JOB, POLICY, RECORDS
from app.domain.coverage import WINDOW_MINUTES, coverage_summary
from app.domain.engine import coverage_summary as engine_coverage_summary
from app.domain.workflow import apply
from app.errors import Missing
from app.http_api import create_server
from app.inventory import ingest
from app.policies import stage
from app.service import CatalogService
from tests.support import PUBLISHER, VIEWER, CatalogCase

COV_VIEWER_TOKEN = "coverage-viewer-token-0001"
COV_EDITOR_TOKEN = "coverage-editor-token-0002"
COV_PUBLISHER_TOKEN = "coverage-publisher-token-0003"

CONTEXT = {"actor": "demo-viewer", "generation": 1}
CHECKSUM = re.compile(r"[0-9a-f]{64}")


def hold_rows(rows, payload, actor="demo-viewer"):
    result = apply("hold_quote_window", payload, rows, POLICY,
                   {**CONTEXT, "actor": actor})
    changes = {row["id"]: row for row in result.get("changes", [])}
    rows[:] = [changes.pop(row["id"], row) for row in rows] + list(changes.values())
    return result["response"]


def write_command(rows, command, payload, actor="demo-viewer"):
    result = apply(command, payload, rows, POLICY, {**CONTEXT, "actor": actor})
    changes = {row["id"]: row for row in result.get("changes", [])}
    rows[:] = [changes.pop(row["id"], row) for row in rows] + list(changes.values())
    return result["response"]


class CoverageMathTests(unittest.TestCase):
    def setUp(self):
        self.rows = deepcopy(RECORDS)

    def summary(self, **updates):
        return coverage_summary({**JOB, **updates}, deepcopy(RECORDS), POLICY, CONTEXT)

    def test_window_granularity_is_thirty_minutes(self):
        self.assertEqual(WINDOW_MINUTES, 30)
        result = self.summary()
        self.assertEqual(result["window_minutes"], 30)
        self.assertEqual(result["granularity_minutes"], 30)

    def test_seed_catalog_counts_all_three_qualified_points(self):
        result = self.summary()
        # V-MILL 78 -> 2; V-ROT 150 -> 5; V-ROUTE 130 -> 4.
        self.assertEqual(result["total_windows"], 11)
        self.assertEqual(result["window_count"], 11)
        self.assertEqual(result["windows"], 11)
        self.assertEqual(result["quotation_windows"], 11)
        # Only points with >=1 window enter the supply-point count.
        self.assertEqual(result["covered_vendors"], 3)
        self.assertEqual(result["vendor_count"], 3)
        self.assertEqual(result["supply_point_count"], 3)
        self.assertEqual(result["qualified_vendors"], 3)
        self.assertEqual(result["qualified_vendor_count"], 3)
        by_id = {row["id"]: row for row in result["vendors"]}
        self.assertEqual({key: by_id[key]["windows"] for key in
                         ("V-MILL", "V-ROT", "V-ROUTE")},
                         {"V-MILL": 2, "V-ROT": 5, "V-ROUTE": 4})
        self.assertTrue(all(row["covered"] for row in result["vendors"]))
        self.assertEqual(result["excluded"], {"expired_certificate": 1, "not_quoting": 1})
        # The engine and app-level re-export expose the same function.
        self.assertIs(engine_coverage_summary, coverage_summary)
        self.assertIs(app_coverage.coverage_summary, coverage_summary)

    def test_floor_division_discards_sub_thirty_remainder(self):
        def vendor(vid, minutes):
            row = deepcopy(RECORDS[0])
            row.update({"id": vid, "sequence": 1, "days": {"ops-42": minutes},
                        "certificates": {"inspection": 300}, "tolerance_um": 12,
                        "site": "wing-a", "state": "quoting"})
            return row

        rows = [vendor("V-ONE", 59), vendor("V-TWO", 29), vendor("V-THREE", 60),
                vendor("V-FOUR", 30)]
        result = coverage_summary(JOB, rows, POLICY, CONTEXT)
        by_id = {row["id"]: row for row in result["vendors"]}
        self.assertEqual({vid: by_id[vid]["windows"] for vid in
                          ("V-ONE", "V-TWO", "V-THREE", "V-FOUR")},
                         {"V-ONE": 1, "V-TWO": 0, "V-THREE": 2, "V-FOUR": 1})
        self.assertEqual(result["qualified_vendors"], 4)
        # V-TWO is qualified but opens no window and is excluded from the count.
        self.assertEqual(result["covered_vendors"], 3)
        self.assertEqual(result["vendor_count"], 3)
        self.assertEqual(result["total_windows"], 1 + 0 + 2 + 1)
        self.assertFalse(by_id["V-TWO"]["covered"])
        self.assertEqual(by_id["V-TWO"]["free_minutes"], 29)

    def test_back_row_qualified_points_are_never_dropped(self):
        # A naive top-10 search page would only see the first ten rows; the
        # coverage pass must visit every vendor regardless of position.
        rows = []
        total = 0
        for index in range(1500):
            minutes = 30 + (index % 120)  # 30..149 -> 1..4 windows
            windows = minutes // 30
            total += windows
            row = deepcopy(RECORDS[1])  # V-ROT template: wing-b, al6061, fits JOB
            row.update({"id": f"V-BACK-{index:04d}", "sequence": 1,
                        "days": {"ops-42": minutes},
                        "certificates": {"inspection": 400}, "tolerance_um": 10})
            rows.append(row)
        # Put the decisive tail point at the very end of the catalog.
        tail = deepcopy(RECORDS[0])
        tail.update({"id": "V-LAST-ROW", "days": {"ops-42": 78},
                     "certificates": {"inspection": 400}})
        rows.append(tail)
        total += 2

        result = coverage_summary(JOB, rows, POLICY, CONTEXT)
        self.assertEqual(result["qualified_vendors"], 1501)
        self.assertEqual(len(result["vendors"]), 1501)
        self.assertEqual(result["total_windows"], total)
        self.assertEqual(sum(row["windows"] for row in result["vendors"]), total)
        ids = {row["id"] for row in result["vendors"]}
        self.assertIn("V-BACK-1499", ids)
        self.assertIn("V-LAST-ROW", ids)
        last = next(row for row in result["vendors"] if row["id"] == "V-LAST-ROW")
        self.assertEqual(last["windows"], 2)

    def test_active_hold_reduces_windows_only_inside_interval(self):
        rows = deepcopy(RECORDS)
        hold_rows(rows, {"rfq": "coverage-card-1", "vendor": "V-MILL", "request": JOB})
        # Hold starts at 160 for 12 minutes and consumes 50 required minutes.
        held = coverage_summary({**JOB, "minute": 171}, rows, POLICY, CONTEXT)
        mill = next(row for row in held["vendors"] if row["id"] == "V-MILL")
        self.assertEqual(mill["held_minutes"], 50)
        self.assertEqual(mill["free_minutes"], 28)
        self.assertEqual(mill["windows"], 0)  # 28 < 30
        self.assertEqual(held["total_windows"], 9)   # 5 + 4
        self.assertEqual(held["covered_vendors"], 2)
        # At minute 172 the hold has expired (start <= minute < expiry).
        expired = coverage_summary({**JOB, "minute": 172}, rows, POLICY, CONTEXT)
        self.assertEqual(expired["total_windows"], 11)
        self.assertEqual(expired["covered_vendors"], 3)
        # Cancelling the hold returns the minutes on the next read.
        hold_id = next(row["id"] for row in rows if row.get("kind") == "hold")
        write_command(rows, "cancel_quote_hold", {"hold": hold_id})
        cancelled = coverage_summary(JOB, rows, POLICY, CONTEXT)
        mill_after = next(row for row in cancelled["vendors"] if row["id"] == "V-MILL")
        self.assertEqual(mill_after["free_minutes"], 78)
        self.assertEqual(mill_after["windows"], 2)
        self.assertEqual((cancelled["total_windows"], cancelled["vendor_count"]), (11, 3))

    def test_suspended_point_is_excluded_and_resume_restores_it(self):
        rows = deepcopy(RECORDS)
        write_command(rows, "suspend_intake", {"id": "V-MILL", "sequence": 4},
                       actor="test-publisher")
        suspended = coverage_summary(JOB, rows, POLICY, CONTEXT)
        self.assertNotIn("V-MILL", {row["id"] for row in suspended["vendors"]})
        self.assertEqual(suspended["excluded"]["not_quoting"], 2)
        self.assertEqual((suspended["total_windows"], suspended["vendor_count"]), (9, 2))
        write_command(rows, "resume_intake", {"id": "V-MILL", "sequence": 5},
                      actor="test-publisher")
        resumed = coverage_summary(JOB, rows, POLICY, CONTEXT)
        self.assertIn("V-MILL", {row["id"] for row in resumed["vendors"]})
        self.assertEqual((resumed["total_windows"], resumed["vendor_count"]), (11, 3))

    def test_malformed_vendor_is_structured_exclusion_not_crash(self):
        rows = deepcopy(RECORDS)
        rows[0]["capacity"] = [0, 85, 55]  # dimension must be >= 1
        result = coverage_summary(JOB, rows, POLICY, CONTEXT)
        self.assertEqual(result["excluded"]["invalid_vendor"], 1)
        self.assertNotIn("V-MILL", {row["id"] for row in result["vendors"]})

    def test_invalid_query_raises_value_error(self):
        with self.assertRaises(ValueError):
            coverage_summary({**JOB, "minute": "not-a-minute"}, deepcopy(RECORDS),
                             POLICY, CONTEXT)


class CoverageServiceTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.generation = self.seed()

    def test_service_summary_is_pinned_to_active_generation(self):
        result = self.catalog.coverage(VIEWER, JOB)
        self.assertEqual(result["generation"], self.generation)
        self.assertEqual(result["revision"], 1)
        self.assertRegex(result["snapshot"], r"[0-9a-f]{64}")
        self.assertEqual((result["total_windows"], result["vendor_count"]), (11, 3))
        # Alternative service spellings and the wrapped HTTP envelope.
        self.assertEqual(self.catalog.coverage_summary(VIEWER, JOB)["total_windows"], 11)
        self.assertEqual(self.catalog.window_coverage(VIEWER, JOB)["vendor_count"], 3)
        wrapped = self.catalog.coverage(VIEWER, {"query": JOB})
        self.assertEqual(wrapped["total_windows"], 11)
        # Every role with search permission can read the coverage summary.
        self.assertEqual(self.catalog.coverage(PUBLISHER, JOB)["total_windows"], 11)
        self.assertEqual(self.catalog.coverage(Actor("http-editor", "editor"), JOB)
                         ["vendor_count"], 3)

    def test_coverage_requires_a_published_catalog(self):
        fresh = CatalogService(self.database.parent / "other.sqlite3")
        with self.assertRaises(Missing):
            fresh.coverage(VIEWER, JOB)

    def test_operate_hold_then_cancel_reflected_on_next_service_read(self):
        held = self.catalog.edit(VIEWER, "operate", {
            "command": "hold_quote_window",
            "payload": {"rfq": "coverage-e2e-hold", "vendor": "V-MILL", "request": JOB},
            "expected_generation": self.generation}, "cov-e2e-hold")
        hold_id = held["response"]["hold"]
        self.assertEqual(held["generation"], self.generation + 1)

        at_171 = self.catalog.coverage(VIEWER, {**JOB, "minute": 171})
        self.assertEqual(at_171["generation"], held["generation"])
        mill = next(row for row in at_171["vendors"] if row["id"] == "V-MILL")
        self.assertEqual((mill["free_minutes"], mill["windows"]), (28, 0))
        self.assertEqual((at_171["total_windows"], at_171["vendor_count"]), (9, 2))

        cancelled = self.catalog.edit(VIEWER, "operate", {
            "command": "cancel_quote_hold",
            "payload": {"hold": hold_id},
            "expected_generation": held["generation"]}, "cov-e2e-cancel")
        restored = self.catalog.coverage(VIEWER, JOB)
        self.assertEqual(restored["generation"], cancelled["generation"])
        mill = next(row for row in restored["vendors"] if row["id"] == "V-MILL")
        self.assertEqual((mill["free_minutes"], mill["windows"]), (78, 2))
        self.assertEqual((restored["total_windows"], restored["vendor_count"]), (11, 3))

    def test_operate_suspend_and_resume_move_points_in_and_out(self):
        suspended = self.catalog.edit(PUBLISHER, "operate", {
            "command": "suspend_intake",
            "payload": {"id": "V-MILL", "sequence": 4},
            "expected_generation": self.generation}, "cov-e2e-suspend")
        summary = self.catalog.coverage(VIEWER, JOB)
        self.assertEqual(summary["generation"], suspended["generation"])
        self.assertNotIn("V-MILL", {row["id"] for row in summary["vendors"]})
        self.assertEqual(summary["total_windows"], 9)

        resumed = self.catalog.edit(PUBLISHER, "operate", {
            "command": "resume_intake",
            "payload": {"id": "V-MILL", "sequence": 5},
            "expected_generation": suspended["generation"]}, "cov-e2e-resume")
        summary = self.catalog.coverage(VIEWER, JOB)
        self.assertEqual(summary["generation"], resumed["generation"])
        self.assertEqual(summary["total_windows"], 11)


class CoverageReleaseSafetyTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.generation = self.seed()

    def test_failed_publication_keeps_old_complete_summary(self):
        before = self.catalog.coverage(VIEWER, JOB)
        self.assertEqual(before["generation"], self.generation)
        new_vendor = {**deepcopy(RECORDS[0]), "id": "V-NEW-FAILED", "sequence": 1,
                      "days": {"ops-42": 300}, "certificates": {"inspection": 400}}

        original_build = releases.build

        def failing_build(db, generation, previous, rows):
            raise RuntimeError("index build failed")

        releases.build = failing_build
        try:
            with self.catalog.store.transaction(write=True) as db:
                ingest(db, [{"id": "V-NEW-FAILED", "sequence": 1, "record": new_vendor}])
                revision = stage(db, {**POLICY, "safety_marker": True}, "test")["revision"]
                with self.assertRaises(RuntimeError):
                    releases.publish(db, revision, self.generation, "test")
        finally:
            releases.build = original_build

        # A brand-new service/cache reads the committed database: the failed
        # transaction rolled back the whole switch and the old summary is intact.
        fresh = CatalogService(self.database)
        after = fresh.coverage(VIEWER, JOB)
        self.assertEqual(after["generation"], self.generation)
        self.assertEqual(after["snapshot"], before["snapshot"])
        self.assertEqual((after["total_windows"], after["vendor_count"]), (11, 3))
        self.assertNotIn("V-NEW-FAILED", {row["id"] for row in after["vendors"]})

    def test_publish_and_rollback_pin_complete_non_mixed_membership(self):
        with self.catalog.store.transaction(write=True) as db:
            extra = {**deepcopy(RECORDS[1]), "id": "V-EXTRA", "sequence": 1,
                     "days": {"ops-42": 200}, "certificates": {"inspection": 400}}
            ingest(db, [{"id": "V-EXTRA", "sequence": 1, "record": extra}])
            revision = stage(db, POLICY, "extra")["revision"]
            second = releases.publish(db, revision, self.generation, "test")["generation"]

        grown = CatalogService(self.database).coverage(VIEWER, JOB)
        self.assertEqual(grown["generation"], second)
        self.assertIn("V-EXTRA", {row["id"] for row in grown["vendors"]})
        extra_row = next(row for row in grown["vendors"] if row["id"] == "V-EXTRA")
        self.assertEqual(extra_row["windows"], 6)  # 200 // 30

        rolled = self.edit("rollback",
                           {"expected_generation": second, "target_generation": self.generation},
                           "cov-rollback")
        back = self.catalog.coverage(VIEWER, JOB)
        self.assertEqual(back["generation"], rolled["generation"])
        self.assertNotIn("V-EXTRA", {row["id"] for row in back["vendors"]})
        self.assertEqual((back["total_windows"], back["vendor_count"]), (11, 3))

    def test_concurrent_reads_during_version_switch_never_mix(self):
        stop_errors = []

        def reader(_index):
            try:
                for _ in range(12):
                    summary = self.catalog.coverage(VIEWER, JOB)
                    if sum(row["windows"] for row in summary["vendors"]) != \
                            summary["total_windows"]:
                        stop_errors.append("reconciliation mismatch")
                        return
                    if not CHECKSUM.fullmatch(summary["snapshot"]):
                        stop_errors.append("bad snapshot")
                        return
                    # The summary is pinned to its own generation inside one
                    # read transaction; that generation's checksum is immutable
                    # even while the live pointer moves under the switcher.
                    with self.catalog.store.transaction() as db:
                        release = releases.get_release(db, summary["generation"])
                    if release["checksum"] != summary["snapshot"] or \
                            release["generation"] != summary["generation"]:
                        stop_errors.append("summary not bound to a complete release")
                        return
            except Exception as exc:  # pragma: no cover - reported below
                stop_errors.append(repr(exc))

        def switcher():
            current = self.generation
            for index in range(6):
                staged = self.edit("stage", {"policy": {**POLICY, "switch_marker": index}},
                                   f"cov-switch-stage-{index}")
                published = self.edit("publish",
                                      {"revision": staged["revision"],
                                       "expected_generation": current},
                                      f"cov-switch-pub-{index}")
                current = published["generation"]
                time.sleep(0.002)
            return current

        with ThreadPoolExecutor(max_workers=9) as pool:
            readers = [pool.submit(reader, i) for i in range(8)]
            switch_future = pool.submit(switcher)
            for future in readers:
                future.result(timeout=60)
            final_generation = switch_future.result(timeout=60)
        self.assertEqual(stop_errors, [])
        self.assertGreater(final_generation, self.generation)


class CoverageHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {COV_VIEWER_TOKEN: VIEWER,
                  COV_EDITOR_TOKEN: Actor("http-editor", "editor"),
                  COV_PUBLISHER_TOKEN: PUBLISHER}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever,
                            kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.generation = self.seed()

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request(verb, path, json.dumps(body) if body is not None else None, headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_http_contract_routes_auth_and_validation(self):
        status, body = self.request("POST", "/v1/coverage", COV_VIEWER_TOKEN, {"query": JOB})
        self.assertEqual(status, 200)
        self.assertEqual(body["generation"], self.generation)
        self.assertEqual((body["total_windows"], body["vendor_count"]), (11, 3))

        # Alias path with the search-style envelope.
        status, alias = self.request("POST", "/v1/coverage-summary", COV_VIEWER_TOKEN,
                                     {"query": JOB})
        self.assertEqual(status, 200)
        self.assertEqual(alias["total_windows"], body["total_windows"])

        # The raw query object is accepted as the body too.
        status, raw = self.request("POST", "/v1/coverage", COV_EDITOR_TOKEN, JOB)
        self.assertEqual(status, 200)
        self.assertEqual(raw["vendor_count"], 3)

        # GET with a JSON-encoded query parameter.
        encoded = urllib.parse.quote(json.dumps(JOB, ensure_ascii=False))
        status, get_body = self.request("GET", f"/v1/coverage?query={encoded}",
                                        COV_PUBLISHER_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(get_body["total_windows"], 11)

        # Authentication and structured validation.
        self.assertEqual(self.request("POST", "/v1/coverage", None, {"query": JOB})[0], 401)
        status, bad = self.request("POST", "/v1/coverage", COV_VIEWER_TOKEN,
                                   {"query": {**JOB, "minute": "bad"}})
        self.assertEqual(status, 400)
        self.assertIn("error", bad)
        status, missing = self.request("POST", "/v1/coverage", COV_VIEWER_TOKEN, {})
        self.assertEqual(status, 400)
        self.assertIn("error", missing)

    def test_http_18_concurrent_reads(self):
        gate = Barrier(18)
        timings = []
        statuses = set()

        def call(_index):
            gate.wait(timeout=10)
            start = time.perf_counter()
            status, body = self.request("POST", "/v1/coverage", COV_VIEWER_TOKEN,
                                        {"query": JOB})
            timings.append((time.perf_counter() - start) * 1000)
            statuses.add(status)
            return body["total_windows"]

        with ThreadPoolExecutor(max_workers=18) as pool:
            totals = list(pool.map(call, range(18)))
        self.assertEqual(statuses, {200})
        self.assertEqual(set(totals), {11})
        self.assertLessEqual(max(timings), 450,
                             f"HTTP coverage took {max(timings):.1f} ms")


class CoverageCliTests(CatalogCase):
    def run_cli(self, *args, input_json=None):
        repo_root = str(Path(__file__).resolve().parents[1])
        return subprocess.run([sys.executable, "-m", "app", "--db", str(self.database),
                               "--role", "viewer", "--actor", VIEWER.name, *args],
                              input=json.dumps(input_json) if input_json is not None else None,
                              capture_output=True, text=True, timeout=20, cwd=repo_root)

    def test_cli_coverage_reads_stdin_and_prints_headline(self):
        self.seed()
        result = self.run_cli("coverage", "-", input_json=JOB)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["total_windows"], 11)
        self.assertEqual(report["vendor_count"], 3)

    def test_cli_coverage_summary_alias_reads_file(self):
        generation = self.seed()
        query_file = self.database.parent / "coverage-query.json"
        query_file.write_text(json.dumps(JOB), encoding="utf-8")
        result = self.run_cli("coverage-summary", str(query_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["generation"], generation)
        self.assertEqual(report["window_count"], 11)


class CoveragePerformanceTests(CatalogCase):
    def _seed_large_catalog(self, vendors=4200):
        import random
        random.seed(109)
        base_generation = self.seed()
        template = deepcopy(RECORDS[1])  # V-ROT: valid for the JOB envelope
        events = []
        for index in range(vendors):
            record = deepcopy(template)
            record["id"] = f"V-BULK-{index:05d}"
            record["site"] = f"wing-{chr(97 + index % 5)}"  # wing-a..wing-e (ACL policy)
            record["tolerance_um"] = random.randint(5, 20)   # always within 20 um
            record["materials"] = ["al6061", "brass"] if index % 2 else ["al6061"]
            record["capacity"] = [random.randint(120, 300), random.randint(90, 220),
                                  random.randint(60, 160)]
            record["certificates"] = {"inspection": random.randint(220, 500)}
            record["days"] = {"ops-42": random.randint(30, 300)}
            record["setup"] = random.randint(10, 40)
            record["units_per_minute"] = random.randint(2, 9)
            events.append({"id": record["id"], "sequence": 1, "record": record})
        with self.catalog.store.transaction(write=True) as db:
            for start in range(0, len(events), 500):
                ingest(db, events[start:start + 500])
            revision = stage(db, POLICY, "bulk-coverage")["revision"]
            return releases.publish(db, revision, base_generation, "bulk")["generation"]

    def test_4200_points_18_concurrent_reads_under_450ms(self):
        generation = self._seed_large_catalog(4200)
        query = {**JOB}
        warm = self.catalog.coverage(VIEWER, query)
        self.assertEqual(warm["generation"], generation)
        # The full catalog is represented, not a truncated front page.
        self.assertGreaterEqual(warm["qualified_vendors"], 4200)
        self.assertEqual(len(warm["vendors"]), warm["qualified_vendors"])
        self.assertEqual(sum(row["windows"] for row in warm["vendors"]),
                         warm["total_windows"])
        expected_total = warm["total_windows"]
        expected_count = warm["vendor_count"]

        workers = 18
        gate = Barrier(workers)
        timings = []

        def read(_index):
            gate.wait(timeout=10)
            start = time.perf_counter()
            result = self.catalog.coverage(VIEWER, query)
            timings.append((time.perf_counter() - start) * 1000)
            return result

        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(read, range(workers)))

        self.assertEqual(len(outcomes), workers)
        self.assertEqual({result["generation"] for result in outcomes}, {generation})
        self.assertEqual({result["total_windows"] for result in outcomes}, {expected_total})
        self.assertEqual({result["vendor_count"] for result in outcomes}, {expected_count})
        slowest = max(timings)
        print(f"\n[perf] 18 concurrent coverage reads over 4200 points: "
              f"slowest {slowest:.2f} ms, median {sorted(timings)[9]:.2f} ms, "
              f"total_windows={expected_total}, covered={expected_count}")
        self.assertLessEqual(slowest, 450,
                             f"coverage took {slowest:.1f} ms, budget is 450 ms")

    def test_cold_burst_on_fresh_cache_still_within_budget(self):
        self._seed_large_catalog(4200)
        fresh = CatalogService(self.database)
        query = {**JOB}
        workers = 18
        gate = Barrier(workers)
        timings = []

        def read(_index):
            gate.wait(timeout=10)
            start = time.perf_counter()
            fresh.coverage(VIEWER, query)
            timings.append((time.perf_counter() - start) * 1000)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(read, range(workers)))
        self.assertLessEqual(max(timings), 450,
                             f"cold coverage burst slowest {max(timings):.1f} ms")


if __name__ == "__main__":
    unittest.main()
