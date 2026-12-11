"""Unit tests for the pure helpers in jobs.py (no docker, nothing written to disk)."""

import copy
import os
import sys
import tempfile
import unittest

# Keep store.save() (should anything call it) away from the real /state.
os.environ["STATE_FILE"] = os.path.join(tempfile.mkdtemp(prefix="updater-test-"), "state.json")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import checks  # noqa: E402
import jobs  # noqa: E402
import store  # noqa: E402


def result(name, stack="apps", status="update", running="1.0", available="1.1"):
    return {"name": name, "stack": stack, "status": status, "status_text": f"{status} text",
            "running": {"display": running}, "available_text": available}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._saved = copy.deepcopy(store.data)

    def tearDown(self):
        store.data.clear()
        store.data.update(self._saved)

    def use(self, *results):
        store.data["containers"] = {r["name"]: r for r in results}


class OrderTests(StoreCase):
    def test_last_containers_go_last_in_order(self):
        names = ["cloudflared_tunnel", "pihole", "zeta", "caddy", "alpha", "dnscrypt-proxy"]
        ordered = sorted((result(n) for n in names), key=jobs._order)
        self.assertEqual([r["name"] for r in ordered],
                         ["alpha", "zeta", "pihole", "caddy", "dnscrypt-proxy", "cloudflared_tunnel"])

    def test_stack_then_name(self):
        ordered = sorted([result("b", "s2"), result("a", "s2"), result("c", "s1")], key=jobs._order)
        self.assertEqual([r["name"] for r in ordered], ["c", "a", "b"])


class PlanTests(StoreCase):
    def test_update_all_picks_available_only(self):
        self.use(result("pihole"), result("web", status="restart"), result("db", status="ok"),
                 result("x", status="error"))
        self.assertEqual([r["name"] for r in jobs.plan()], ["web", "pihole"])

    def test_named_deduplicated_and_ordered(self):
        self.use(result("pihole"), result("web", status="ok"))
        self.assertEqual([r["name"] for r in jobs.plan(["pihole", "web", "pihole"])], ["web", "pihole"])


class ProblemsTests(StoreCase):
    def test_all_fine(self):
        self.use(result("web"), result("db", status="ok"))
        self.assertEqual(jobs.problems(["web", "db"]), [])

    def test_unknown_container(self):
        self.use()
        found = jobs.problems(["ghost"])
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("ghost: no such running container"))

    def test_not_updatable_status(self):
        self.use(result("built", status="local"))
        self.assertEqual(jobs.problems(["built"]), ["built: local text"])

    def test_own_stack_refused(self):
        self.use(result("updater", stack=checks.SELF_PROJECT))
        self.assertEqual(jobs.problems(["updater"]), ["updater: update text"])


class BriefTests(unittest.TestCase):
    def test_fields(self):
        self.assertEqual(jobs.brief(result("web")), {"name": "web", "stack": "apps", "status": "update",
                                                     "running": "1.0", "available": "1.1"})

    def test_missing_available_text(self):
        r = result("web")
        del r["available_text"]
        self.assertIsNone(jobs.brief(r)["available"])


class NewJobTests(unittest.TestCase):
    def test_update_targets_available(self):
        job = jobs._new_job(result("web"))
        self.assertEqual((job["container"], job["from"], job["to"], job["status"]), ("web", "1.0", "1.1", "queued"))
        self.assertEqual(len(job["id"]), 10)
        self.assertEqual(job["log"], [])
        self.assertIsNone(job["started"])

    def test_ok_keeps_running_version(self):
        job = jobs._new_job(result("web", status="ok", available="9.9"))
        self.assertEqual(job["to"], "1.0")

    def test_update_without_text_falls_back(self):
        job = jobs._new_job(result("web", available=None))
        self.assertEqual(job["to"], "1.0")

    def test_ids_unique(self):
        self.assertNotEqual(jobs._new_job(result("a"))["id"], jobs._new_job(result("a"))["id"])


class BusyTests(StoreCase):
    def test_busy(self):
        store.data["jobs"] = [{"status": "updated"}, {"status": "failed"}]
        self.assertFalse(jobs.busy())
        store.data["jobs"].append({"status": "running"})
        self.assertTrue(jobs.busy())


class ShortTests(unittest.TestCase):
    def test_strips_prefix_and_truncates(self):
        self.assertEqual(jobs._short("sha256:0123456789abcdef0123"), "0123456789ab")

    def test_none(self):
        self.assertEqual(jobs._short(None), "?")


class LoggerTests(unittest.TestCase):
    def test_appends_stamped_lines(self):
        job = {"container": "web", "log": []}
        jobs._logger(job)("hello")
        self.assertEqual(len(job["log"]), 1)
        self.assertRegex(job["log"][0], r"^\d\d:\d\d:\d\d hello$")

    def test_trims_keeping_start_and_newest(self):
        job = {"container": "web", "log": []}
        say = jobs._logger(job)
        total = jobs.MAX_LOG_LINES + 50
        for i in range(total):
            say(f"line {i}")
        lines = job["log"]
        self.assertLessEqual(len(lines), jobs.MAX_LOG_LINES + 1)
        self.assertTrue(lines[0].endswith("line 0"))
        self.assertTrue(lines[99].endswith("line 99"))
        self.assertEqual(lines[100], "… older output trimmed …")
        self.assertTrue(lines[-1].endswith(f"line {total - 1}"))


if __name__ == "__main__":
    unittest.main()
