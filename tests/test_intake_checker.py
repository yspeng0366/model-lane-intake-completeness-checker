import math
import unittest
import sys
import os

# Ensure the src directory is importable
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.intake_checker import (
    check_intake,
    summarize_intakes,
    collect_evidence_stub,
    STEPS,
)


def make_evidence(step_statuses):
    """Utility to build a full evidence dict from a mapping step->(status, ts, summary?)."""
    now = 1_700_000_000  # example now timestamp
    ev = {}
    for step in STEPS:
        if step not in step_statuses:
            continue
        info = step_statuses[step]
        payload = {"status": info[0], "ts": info[1]}
        if len(info) > 2:
            payload["summary"] = info[2]
        ev[step] = payload
    return ev


class TestIntakeChecker(unittest.TestCase):
    def setUp(self):
        self.now = 1_700_000_000  # example current timestamp

    # 1. all ok, correct order
    def test_all_ok_complete(self):
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100),
                "pool_endpoint_added": ("ok", self.now - 90),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertEqual(res["verdict"], "complete")
        self.assertIsNone(res["next_step"])

    # 2. missing step
    def test_missing_step(self):
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100),
                "pool_endpoint_added": ("ok", self.now - 90),
                # registry missing
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertEqual(res["verdict"], "incomplete")
        self.assertIn("registry_routing_written", res["missing_steps"])
        self.assertEqual(res["next_step"], "registry_routing_written")

    # 3. failed status
    def test_failed_status(self):
        evidence = make_evidence(
            {
                "connector_verified": ("failed", self.now - 100),
                "pool_endpoint_added": ("ok", self.now - 90),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertIn("connector_verified", res["failed_steps"])
        self.assertEqual(res["next_step"], "connector_verified")
        self.assertEqual(res["verdict"], "incomplete")

    # 4. pending status
    def test_pending_status(self):
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100),
                "pool_endpoint_added": ("pending", self.now - 90),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertIn("pool_endpoint_added", res["pending_steps"])
        self.assertEqual(res["next_step"], "pool_endpoint_added")
        self.assertEqual(res["verdict"], "incomplete")

    # 5. stale step
    def test_stale_step(self):
        old_ts = self.now - 700_000  # exceeds default 604800
        evidence = make_evidence(
            {
                "connector_verified": ("ok", old_ts),
                "pool_endpoint_added": ("ok", self.now - 90),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertIn("connector_verified", res["stale_steps"])
        self.assertIn(
            "Step 'connector_verified' is stale (age exceeds the configured limit).", res["warnings"]
        )
        self.assertEqual(res["verdict"], "incomplete")

    # 6. future step
    def test_future_step(self):
        future_ts = self.now + 1000  # exceeds default skew 300
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100),
                "pool_endpoint_added": ("ok", future_ts),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertIn("pool_endpoint_added", res["future_steps"])
        self.assertIn(
            "Step 'pool_endpoint_added' timestamp is in the future beyond allowed skew.",
            res["warnings"],
        )
        self.assertEqual(res["verdict"], "incomplete")

    # 7. order violation
    def test_order_violation(self):
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 50),
                "pool_endpoint_added": ("ok", self.now - 90),  # earlier than previous
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertEqual(len(res["order_violations"]), 1)
        self.assertEqual(
            res["order_violations"][0],
            {"earlier": "connector_verified", "later": "pool_endpoint_added"},
        )
        self.assertIn(
            "Step order violation: 'connector_verified' occurs after 'pool_endpoint_added'.",
            res["warnings"],
        )
        self.assertEqual(res["verdict"], "incomplete")

    # 8. equal timestamps (no violation)
    def test_equal_timestamps(self):
        ts = self.now - 100
        evidence = make_evidence(
            {step: ("ok", ts) for step in STEPS}
        )
        res = check_intake(evidence, self.now)
        self.assertEqual(res["order_violations"], [])
        self.assertEqual(res["verdict"], "complete")

    # 9. unknown key raises
    def test_unknown_key(self):
        evidence = {"unknown_step": {"status": "ok", "ts": self.now}}
        with self.assertRaises(ValueError):
            check_intake(evidence, self.now)

    # 10. evidence not dict raises TypeError
    def test_evidence_not_dict(self):
        with self.assertRaises(TypeError):
            check_intake(["not", "a", "dict"], self.now)

    # 11. bool timestamp raises ValueError
    def test_bool_timestamp(self):
        evidence = {"connector_verified": {"status": "ok", "ts": True}}
        with self.assertRaises(ValueError):
            check_intake(evidence, self.now)

    # 12. NaN timestamp raises ValueError
    def test_nan_timestamp(self):
        evidence = {"connector_verified": {"status": "ok", "ts": float('nan')}}
        with self.assertRaises(ValueError):
            check_intake(evidence, self.now)

    # 13. Inf timestamp raises ValueError
    def test_inf_timestamp(self):
        evidence = {"connector_verified": {"status": "ok", "ts": float('inf')}}
        with self.assertRaises(ValueError):
            check_intake(evidence, self.now)

    # 14. negative timestamp raises ValueError
    def test_negative_timestamp(self):
        evidence = {"connector_verified": {"status": "ok", "ts": -10}}
        with self.assertRaises(ValueError):
            check_intake(evidence, self.now)

    # 15. illegal status raises ValueError
    def test_illegal_status(self):
        evidence = {"connector_verified": {"status": "unknown", "ts": self.now}}
        with self.assertRaises(ValueError):
            check_intake(evidence, self.now)

    # 16. summary not string raises ValueError
    def test_summary_not_string(self):
        evidence = {"connector_verified": {"status": "ok", "ts": self.now, "summary": 123}}
        with self.assertRaises(ValueError):
            check_intake(evidence, self.now)

    # 17. secret-like sk- pattern
    def test_secret_like_sk(self):
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100, "token " + "sk-" + "A"*12),
                "pool_endpoint_added": ("ok", self.now - 90),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertIn("connector_verified", res["secret_like_steps"])
        self.assertIn(
            "Step 'connector_verified' contains possible secret in summary.", res["warnings"]
        )
        self.assertEqual(res["verdict"], "incomplete")

    # 18. secret-like bearer pattern
    def test_secret_like_bearer(self):
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100, "Authorization: Bearer abcdef123456"),
                "pool_endpoint_added": ("ok", self.now - 90),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertIn("connector_verified", res["secret_like_steps"])
        self.assertEqual(res["verdict"], "incomplete")

    # 19. summarize empty list
    def test_summarize_empty(self):
        summary = summarize_intakes([])
        self.assertEqual(summary, {"total": 0, "complete": 0, "incomplete": 0})

    # 20. summarize mixed results
    def test_summarize_mixed(self):
        base = check_intake({}, self.now)
        ok_res = dict(base, verdict="complete")
        inc_res = dict(base, verdict="incomplete")
        summary = summarize_intakes([ok_res, inc_res, ok_res])
        self.assertEqual(summary, {"total": 3, "complete": 2, "incomplete": 1})

    # 21. summarize invalid verdict raises
    def test_summarize_invalid_verdict(self):
        with self.assertRaises(ValueError):
            summarize_intakes([dict(check_intake({}, self.now), verdict="unknown")])

    # 22. summarize non-list raises TypeError
    def test_summarize_not_list(self):
        with self.assertRaises(TypeError):
            summarize_intakes("not a list")

    # 23. stub raises NotImplementedError
    def test_collect_evidence_stub(self):
        with self.assertRaises(NotImplementedError):
            collect_evidence_stub()

    # 24. next_step detection when first non-ok is later in order
    def test_next_step_detection(self):
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100),
                "pool_endpoint_added": ("ok", self.now - 90),
                # third step pending
                "registry_routing_written": ("pending", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        self.assertEqual(res["next_step"], "registry_routing_written")
        self.assertIn("registry_routing_written", res["pending_steps"])

    # 25. warnings do not echo raw summary
    def test_warnings_do_not_echo_summary(self):
        secret_summary = "sk-" + "S"*12
        evidence = make_evidence(
            {
                "connector_verified": ("ok", self.now - 100, secret_summary),
                "pool_endpoint_added": ("ok", self.now - 90),
                "registry_routing_written": ("ok", self.now - 80),
                "dispatch_task_verified": ("ok", self.now - 70),
                "dashboard_synced": ("ok", self.now - 60),
            }
        )
        res = check_intake(evidence, self.now)
        for w in res["warnings"]:
            self.assertNotIn(secret_summary, w)



class TestHardening(unittest.TestCase):
    now = 1_700_000_000
    def full(self, **over):
        ev={s:{"status":"ok","ts":self.now-50+i*10} for i,s in enumerate(STEPS)}
        ev.update(over); return ev
    def test_huge_int_ts_rejected_not_overflow(self):
        with self.assertRaises(ValueError):
            check_intake(self.full(connector_verified={"status":"ok","ts":10**400}), self.now)
    def test_unhashable_status_rejected(self):
        with self.assertRaises(ValueError):
            check_intake(self.full(connector_verified={"status":["ok"],"ts":self.now}), self.now)
    def test_extra_field_rejected(self):
        with self.assertRaises(ValueError):
            check_intake(self.full(connector_verified={"status":"ok","ts":self.now,"extra_field":"x"}), self.now)
    def test_secret_in_failed_step_flagged(self):
        r=check_intake(self.full(connector_verified={"status":"failed","ts":self.now,"summary":"sk-"+"A"*12}), self.now)
        self.assertIn("connector_verified", r["secret_like_steps"]); self.assertEqual(r["verdict"],"incomplete")
    def test_bearer_short_word_not_flagged(self):
        r=check_intake(self.full(connector_verified={"status":"ok","ts":self.now-50,"summary":"bearer token ok"}), self.now)
        self.assertEqual(r["secret_like_steps"], [])

    def test_order_across_pending_step(self):
        ev=self.full(connector_verified={"status":"ok","ts":self.now-10},
                     pool_endpoint_added={"status":"pending","ts":self.now-9},
                     registry_routing_written={"status":"ok","ts":self.now-20})
        r=check_intake(ev,self.now)
        self.assertEqual(r["order_violations"],[{"earlier":"connector_verified","later":"registry_routing_written"}])
    def test_big_int_precision_order(self):
        big=2**53+1
        ev={s:{"status":"ok","ts":big+i} for i,s in enumerate(STEPS)}
        ev["pool_endpoint_added"]={"status":"ok","ts":big-1}
        r=check_intake(ev,big+100)
        self.assertTrue(r["order_violations"])
    def test_secret_sk_proj(self):
        r=check_intake(self.full(connector_verified={"status":"ok","ts":self.now-50,"summary":"sk-proj-"+"A"*16}),self.now)
        self.assertIn("connector_verified",r["secret_like_steps"])
    def test_exception_does_not_echo_input(self):
        secret="sk-"+"Z"*16
        try:
            check_intake({secret:{"status":"ok","ts":1}},self.now); self.fail("should raise")
        except ValueError as e:
            self.assertNotIn(secret,str(e))
    def test_summarize_requires_full_result(self):
        with self.assertRaises(ValueError):
            summarize_intakes([{"verdict":"complete"}])

if __name__ == "__main__":
    unittest.main()
