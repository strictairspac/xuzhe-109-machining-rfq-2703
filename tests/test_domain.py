from copy import deepcopy
from unittest import TestCase

from app.domain.capability import orientation
from app.domain.contracts import DEMOS, JOB, POLICY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply


class RFQTests(TestCase):
    def setUp(self):
        self.rows = deepcopy(RECORDS)
        self.context = {"actor": "demo-viewer", "generation": 1}

    def query(self, **updates):
        return evaluate({**JOB, **updates}, self.rows, POLICY, self.context)

    def write(self, command, payload, actor="demo-viewer"):
        result = apply(command, payload, self.rows, POLICY, {**self.context, "actor": actor})
        changes = {row["id"]: row for row in result.get("changes", [])}
        self.rows = [changes.pop(row["id"], row) for row in self.rows] + list(changes.values())
        return result["response"]

    def test_demo_exercises_three_routing_paths(self):
        for sample, expected in DEMOS:
            result = evaluate(sample, self.rows, POLICY, self.context)
            self.assertEqual(next(iter(result["items"]), {}).get("id"), expected)
        self.assertEqual([row["route"] for row in self.query()["items"]],
                         ["direct", "turned_axes", "approved_alternate"])

    def test_rotating_exact_fit_respects_axis_lock(self):
        self.assertEqual(orientation((110, 60, 35), (60, 110, 35), True), (1, 0, 2))
        result = self.query(axis_locked=True)
        self.assertNotIn("V-ROT", {row["id"] for row in result["items"]})
        self.assertEqual(result["excluded"]["fixture_limit"], 1)

    def test_expiry_is_a_hard_boundary_even_on_alternate_route(self):
        result = self.query(minute=188)
        self.assertEqual(result["excluded"]["expired_certificate"], 2)
        self.assertNotIn("V-ROUTE", {row["id"] for row in result["items"]})

    def test_dirty_vendor_dimensions_fall_back_to_rotated_shop(self):
        self.rows[0]["capacity"] = [0, 85, 55]
        result = self.query()
        self.assertEqual(result["excluded"]["invalid_vendor"], 1)
        self.assertEqual(result["items"][0]["id"], "V-ROT")

    def test_held_window_excludes_other_buyers_throughout_expiry_interval(self):
        hold = {"rfq": "supplier-card-15", "vendor": "V-MILL", "request": JOB}
        self.write("hold_quote_window", hold)
        self.assertEqual(self.query(minute=171)["items"][0]["id"], "V-ROT")
        self.assertEqual(self.query(minute=172)["items"][0]["id"], "V-MILL")
        with self.assertRaisesRegex(ValueError, "capacity"):
            self.write("hold_quote_window", hold, "other-buyer")

    def test_cancellation_owner_is_checked_and_capacity_returns(self):
        request = {"rfq": "supplier-card-11", "vendor": "V-MILL", "request": JOB}
        hold = self.write("hold_quote_window", request)["hold"]
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.write("cancel_quote_hold", {"hold": hold}, "other-buyer")
        self.assertEqual(self.write("cancel_quote_hold", {"hold": hold})["state"], "cancelled")
        self.assertEqual(self.query()["items"][0]["available_minutes"], 78)

    def test_retry_does_not_spend_capacity_again_or_change_scope(self):
        request = {"rfq": "supplier-card-11", "vendor": "V-MILL", "request": JOB}
        result = self.write("hold_quote_window", request)
        replay = self.write("hold_quote_window", request)
        self.assertEqual(result["hold"], replay["hold"])
        self.assertTrue(replay["reused"])
        with self.assertRaisesRegex(ValueError, "already fixed"):
            self.write("hold_quote_window", {**request, "vendor": "V-ROT"})

    def test_delayed_supplier_updates_cannot_resurrect_fulfillment(self):
        self.write("suspend_intake", {"id": "V-MILL", "sequence": 4})
        self.assertEqual(self.query()["items"][0]["id"], "V-ROT")
        with self.assertRaisesRegex(ValueError, "newer"):
            self.write("resume_intake", {"id": "V-MILL", "sequence": 3})
        self.write("resume_intake", {"id": "V-MILL", "sequence": 5})
        self.assertEqual(self.query()["items"][0]["id"], "V-MILL")

    def test_capacity_ceil_for_nondivisible_batch(self):
        row = self.query(quantity=113)["items"][0]
        self.assertEqual((row["required_minutes"], row["remaining_after"]), (51, 27))

    def test_logical_clock_rejects_backdated_hold_overlap(self):
        self.write("hold_quote_window", {"rfq": "latest", "vendor": "V-MILL", "request": {**JOB, "minute": 161}})
        with self.assertRaisesRegex(ValueError, "clock"):
            self.write("hold_quote_window", {"rfq": "backdated", "vendor": "V-MILL", "request": JOB})
