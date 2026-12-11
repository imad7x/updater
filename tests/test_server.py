"""Unit tests for the JSON payloads in server.py (no HTTP server started, store in memory)."""

import copy
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ["STATE_FILE"] = os.path.join(tempfile.mkdtemp(prefix="updater-test-"), "state.json")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import server  # noqa: E402
import store  # noqa: E402


def result(name, status):
    return {"name": name, "status": status}


def job(job_id, container, status):
    return {"id": job_id, "container": container, "stack": "apps", "status": status,
            "message": "", "from": "1.0", "to": "1.1", "created": "c", "started": None,
            "finished": None, "log": ["line 1"], "extra": "not in brief"}


class PayloadCase(unittest.TestCase):
    def setUp(self):
        self._saved = copy.deepcopy(store.data)
        store.data.update({"last_check": "2026-12-11T10:00:00+05:30", "check_error": None,
                           "containers": {}, "jobs": []})
        patches = [mock.patch.object(server.notes, "brief", side_effect=lambda name: f"notes:{name}"),
                   mock.patch.object(server.jobs, "busy", return_value=False)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        store.data.clear()
        store.data.update(self._saved)


class CountsTest(unittest.TestCase):
    def test_every_group_present(self):
        counts = server._counts([result("a", "update"), result("b", "update"), result("c", "ok")])
        self.assertEqual(set(counts), set(server._GROUP))
        self.assertEqual(counts["update"], 2)
        self.assertEqual(counts["ok"], 1)
        self.assertEqual(counts["error"], 0)


class JobBriefTest(unittest.TestCase):
    def test_none(self):
        self.assertIsNone(server._job_brief(None))

    def test_keeps_only_brief_keys(self):
        brief = server._job_brief(job("j1", "web", "done"))
        self.assertEqual(brief["id"], "j1")
        self.assertNotIn("log", brief)
        self.assertNotIn("extra", brief)
        self.assertEqual(len(brief), 10)


class StatusPayloadTest(PayloadCase):
    def test_order_jobs_and_notes(self):
        store.data["containers"] = {n: result(n, s) for n, s in
                                    [("zeta", "ok"), ("alpha", "update"), ("err", "error"),
                                     ("loc", "local"), ("beta", "restart")]}
        store.data["jobs"] = [job("old", "zeta", "done"), job("run", "alpha", "running"),
                              job("q", "beta", "queued"), job("new", "loc", "failed")]
        payload = server.status_payload()
        self.assertEqual([c["name"] for c in payload["containers"]],
                         ["alpha", "beta", "err", "zeta", "loc"])
        by_name = {c["name"]: c for c in payload["containers"]}
        self.assertEqual(by_name["alpha"]["job"]["id"], "run")
        self.assertEqual(by_name["beta"]["job"]["id"], "q")
        self.assertIsNone(by_name["zeta"]["job"])
        self.assertEqual(by_name["alpha"]["notes"], "notes:alpha")
        self.assertIsNone(by_name["zeta"]["notes"])
        self.assertEqual(payload["current"]["id"], "run")
        self.assertEqual(payload["current"]["log"], ["line 1"])
        self.assertEqual([j["id"] for j in payload["queue"]], ["q"])
        self.assertEqual([j["id"] for j in payload["jobs"]], ["new", "old"])  # newest first
        self.assertEqual(payload["counts"]["update"], 1)
        self.assertEqual(payload["last_check"], "2026-12-11T10:00:00+05:30")
        for key in ("now", "tz", "schedule", "next_check", "checking", "check_error"):
            self.assertIn(key, payload)

    def test_current_log_is_a_copy(self):
        store.data["jobs"] = [job("run", "alpha", "running")]
        payload = server.status_payload()
        payload["current"]["log"].append("more")
        self.assertEqual(store.data["jobs"][0]["log"], ["line 1"])

    def test_empty(self):
        payload = server.status_payload()
        self.assertEqual(payload["containers"], [])
        self.assertIsNone(payload["current"])
        self.assertEqual(payload["queue"], [])


class SummaryPayloadTest(PayloadCase):
    def test_counts(self):
        store.data["containers"] = {n: result(n, s) for n, s in
                                    [("a", "update"), ("b", "restart"), ("c", "ok"),
                                     ("d", "error"), ("e", "local")]}
        store.data["check_error"] = {"at": "t", "message": "registry down"}
        summary = server.summary_payload()
        self.assertEqual(summary["available"], 2)
        self.assertEqual(summary["checked"], 3)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["check_error"], "registry down")
        self.assertFalse(summary["updating"])
        self.assertIn("next_check", summary)

    def test_no_error(self):
        self.assertIsNone(server.summary_payload()["check_error"])


if __name__ == "__main__":
    unittest.main()
