"""Unit tests for store.py: load/save round trips and the job list, in a temp dir."""

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ["STATE_FILE"] = os.path.join(tempfile.mkdtemp(prefix="updater-test-"), "state.json")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import store  # noqa: E402


def job(job_id, status="done"):
    return {"id": job_id, "status": status, "message": ""}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self._saved = copy.deepcopy(store.data)
        self._path = store.PATH
        self.folder = tempfile.mkdtemp(prefix="updater-store-")
        store.PATH = os.path.join(self.folder, "state.json")
        store.data.update({"last_check": None, "check_error": None, "containers": {}, "jobs": []})

    def tearDown(self):
        store.PATH = self._path
        store.data.clear()
        store.data.update(self._saved)
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, text):
        with open(store.PATH, "w") as file:
            file.write(text)

    def test_load_missing_file_keeps_defaults(self):
        store.load()
        self.assertEqual(store.data["jobs"], [])
        self.assertIsNone(store.data["last_check"])

    def test_load_corrupt_json_keeps_defaults(self):
        self.write("{not json")
        with self.assertLogs("store", level="ERROR"):
            store.load()
        self.assertEqual(store.data["containers"], {})

    def test_load_marks_live_jobs_interrupted(self):
        self.write(json.dumps({"last_check": "2026-12-11T10:00:00",
                               "jobs": [job("a"), job("b", "running"), job("c", "queued")],
                               "unknown_key": 1}))
        store.load()
        self.assertEqual(store.data["last_check"], "2026-12-11T10:00:00")
        self.assertEqual([j["status"] for j in store.data["jobs"]], ["done", "failed", "failed"])
        self.assertIn("interrupted", store.data["jobs"][1]["message"])
        self.assertNotIn("unknown_key", store.data)
        self.assertEqual(store.data["containers"], {})  # missing key keeps its default

    def test_save_round_trip_and_no_temp_left(self):
        store.data["containers"] = {"web": {"name": "web", "status": "ok"}}
        store.data["last_check"] = "2026-12-11T11:00:00"
        store.save()
        self.assertFalse(os.path.exists(store.PATH + ".tmp"))
        with open(store.PATH) as file:
            self.assertEqual(json.load(file)["containers"]["web"]["status"], "ok")
        store.data["containers"] = {}
        store.load()
        self.assertEqual(store.data["last_check"], "2026-12-11T11:00:00")
        self.assertIn("web", store.data["containers"])

    def test_add_job_drops_oldest_finished(self):
        store.data["jobs"] = [job("live", "running")] + [job(f"j{i}") for i in range(store.MAX_JOBS - 1)]
        store.add_job(job("new", "queued"))
        ids = [j["id"] for j in store.data["jobs"]]
        self.assertEqual(len(ids), store.MAX_JOBS)
        self.assertNotIn("j0", ids)
        self.assertEqual(ids[0], "live")
        self.assertEqual(ids[-1], "new")

    def test_add_job_never_drops_live_jobs(self):
        store.data["jobs"] = [job(f"r{i}", "queued") for i in range(store.MAX_JOBS)]
        store.add_job(job("extra", "queued"))
        self.assertEqual(len(store.data["jobs"]), store.MAX_JOBS + 1)

    def test_find_job(self):
        store.add_job(job("x"))
        store.add_job(job("y"))
        self.assertEqual(store.find_job("y")["id"], "y")
        self.assertIsNone(store.find_job("nope"))


if __name__ == "__main__":
    unittest.main()
