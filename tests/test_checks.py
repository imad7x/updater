"""Unit tests for checks.py: statuses, saving and the schedule (dockerops and registry mocked)."""

import copy
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

os.environ["STATE_FILE"] = os.path.join(tempfile.mkdtemp(prefix="updater-test-"), "state.json")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import checks  # noqa: E402
import registry  # noqa: E402
import store  # noqa: E402

TZ = checks.LOCAL_TZ
NEW, OLD = "sha256:" + "n" * 64, "sha256:" + "o" * 64


def container(name, ref="ghcr.io/acme/app:latest", project="apps", image_id="img-old",
              digests=("ghcr.io/acme/app@" + OLD,), service=None, config_hash="h1"):
    return {"name": name, "ref": ref, "project": project, "service": service or name,
            "image_id": image_id, "image_repo_digests": list(digests),
            "config_files": ["/docker/apps/compose.yaml"] if project else [],
            "env_files": [], "working_dir": "/docker/apps", "config_hash": config_hash,
            "image_labels": {"org.opencontainers.image.version": "1.0"},
            "image_created": "2026-01-01T00:00:00Z"}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._saved = copy.deepcopy(store.data)
        patch = mock.patch.object(store, "save")
        self.store_save = patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        store.data.clear()
        store.data.update(self._saved)


class NotCheckableTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(checks.dockerops, "missing_compose_files", return_value=[])
        self.missing = patch.start()
        self.addCleanup(patch.stop)

    def test_reasons(self):
        self.assertEqual(checks._not_checkable(container("u", project="updater")), ("local", "built locally"))
        self.assertEqual(checks._not_checkable(container("p", ref="x/y@sha256:" + "a" * 64)),
                         ("local", "pinned to a digest"))
        self.assertEqual(checks._not_checkable(container("b", digests=())), ("local", "built locally"))
        self.assertEqual(checks._not_checkable(container("r", project="")),
                         ("nocompose", "not started by docker compose"))
        self.assertIsNone(checks._not_checkable(container("ok")))

    def test_missing_compose_file(self):
        self.missing.return_value = ["/docker/apps/compose.yaml"]
        self.assertEqual(checks._not_checkable(container("m")),
                         ("nocompose", "compose file /docker/apps/compose.yaml is missing"))


class HelperTests(unittest.TestCase):
    def test_has_digest(self):
        image = {"RepoDigests": ["ghcr.io/acme/app@" + NEW]}
        self.assertTrue(checks._has_digest(image, NEW))
        self.assertFalse(checks._has_digest(image, OLD))
        self.assertFalse(checks._has_digest({"RepoDigests": None}, NEW))

    def test_describe_texts(self):
        base = {"running": {"display": "1.0"}, "available": None}
        texts = {s: checks._describe(base | {"status": s, "reason": r})
                 for s, r in (("ok", ""), ("local", "built locally"), ("local", "pinned to a digest"),
                              ("nocompose", "x"), ("error", "timeout"))}
        self.assertEqual(texts["ok"]["available_text"], "Up to date")
        self.assertEqual(texts["error"]["status_text"], "Check failed: timeout")
        self.assertIsNone(texts["error"]["available_text"])
        self.assertEqual(checks._describe(base | {"status": "local", "reason": "pinned to a digest"})
                         ["status_text"], "Pinned to a digest")
        self.assertEqual(texts["nocompose"]["status_text"], "Can't update: x")

    def test_parallel_turns_failures_into_values(self):
        def lookup(ref):
            if ref == "bad":
                raise registry.RegistryError("401 from registry")
            if ref == "odd":
                raise ValueError("boom")
            return ref.upper()

        with self.assertLogs("check", "ERROR"):
            out = checks._parallel(lookup, {"a": "a", "b": "bad", "c": "odd"})
        self.assertEqual(out["a"], "A")
        self.assertIsInstance(out["b"], registry.RegistryError)
        self.assertIsInstance(out["c"], RuntimeError)
        self.assertIn("unexpected error: boom", str(out["c"]))
        self.assertEqual(checks._parallel(lookup, {}), {})


class CheckTests(StoreCase):
    """A whole check with docker and the registries faked."""

    def setUp(self):
        super().setUp()
        self.containers = [
            container("upd"),                                         # registry moved, not pulled
            container("rst", ref="ghcr.io/acme/rst:latest", image_id="img-old"),  # pulled, not recreated
            container("same", ref="ghcr.io/acme/same:latest", image_id="img-same", config_hash="stale"),
            container("err", ref="ghcr.io/acme/err:latest"),
            container("self", project="updater"),
        ]
        local = {
            "ghcr.io/acme/app:latest": {"Id": "img-old", "RepoDigests": ["ghcr.io/acme/app@" + OLD]},
            "ghcr.io/acme/rst:latest": {"Id": "img-new", "RepoDigests": ["ghcr.io/acme/rst@" + NEW],
                                        "Config": {"Labels": {"org.opencontainers.image.version": "1.1"}},
                                        "Created": "2026-02-01T00:00:00Z"},
            "ghcr.io/acme/same:latest": {"Id": "img-same", "RepoDigests": ["ghcr.io/acme/same@" + NEW]},
        }

        def remote_digest(ref):
            if ref.repository == "acme/err":
                raise registry.RegistryError("registry said 503")
            return NEW

        d, r = checks.dockerops, checks.registry
        patches = [
            mock.patch.object(d, "running_containers", return_value=self.containers),
            mock.patch.object(d, "host_arch", return_value="amd64"),
            mock.patch.object(d, "local_images", side_effect=lambda refs: (
                lambda wanted: {k: v for k, v in local.items() if k in wanted})(set(refs))),
            mock.patch.object(d, "missing_compose_files", return_value=[]),
            mock.patch.object(d, "config_hashes", return_value={"upd": "h1", "rst": "h1", "same": "h2",
                                                                "err": "h1"}),
            mock.patch.object(r, "remote_digest", side_effect=remote_digest),
            mock.patch.object(r, "image_config", return_value={
                "labels": {"org.opencontainers.image.version": "1.2"}, "created": "2026-03-01T00:00:00Z"}),
            mock.patch.object(checks.notes, "refresh_async"),
        ]
        mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        self.image_config, self.refresh = mocks[6], mocks[7]

    def test_full_check(self):
        checks._check(None)
        got = store.data["containers"]
        self.assertEqual({n: r["status"] for n, r in got.items()},
                         {"upd": "update", "rst": "restart", "same": "ok", "err": "error", "self": "local"})
        self.assertEqual(got["upd"]["available"]["full"], "1.2")
        self.assertEqual(got["upd"]["remote_digest"], NEW)
        self.assertEqual(got["rst"]["available"]["full"], "1.1")
        self.assertEqual(got["err"]["reason"], "registry said 503")
        self.assertEqual(got["upd"]["running"]["full"], "1.0")
        self.assertTrue(got["same"]["drift"])
        self.assertFalse(got["upd"]["drift"])
        self.assertIsNotNone(store.data["last_check"])
        self.assertIsNone(store.data["check_error"])
        self.image_config.assert_called_once()  # only the image that moved
        self.refresh.assert_called_once()
        self.store_save.assert_called()

    def test_image_config_failure_still_update(self):
        self.image_config.side_effect = registry.RegistryError("manifest 404")
        checks._check({"upd"})
        result = store.data["containers"]["upd"]
        self.assertEqual(result["status"], "update")
        self.assertEqual(result["available"]["display"], "newer image")

    def test_partial_check_keeps_others_and_drops_stopped(self):
        store.data["containers"] = {"same": {"status": "old"}, "gone": {"status": "ok"}}
        store.data["last_check"] = "before"
        checks._check({"upd"})
        self.assertEqual(set(store.data["containers"]), {"upd", "same"})
        self.assertEqual(store.data["containers"]["same"], {"status": "old"})
        self.assertEqual(store.data["last_check"], "before")

    def test_drift_failure_is_not_fatal(self):
        checks.dockerops.config_hashes.side_effect = checks.dockerops.DockerError("compose broke")
        with self.assertLogs("check", "WARNING"):
            checks._check(None)
        self.assertFalse(any(r["drift"] for r in store.data["containers"].values()))

    def test_failed_check_recorded(self):
        checks.dockerops.running_containers.side_effect = RuntimeError("docker socket gone")
        with self.assertLogs("check", "ERROR"):
            checks.run_check()
        self.assertEqual(store.data["check_error"]["message"], "docker socket gone")
        self.assertFalse(checks.checking)
        self.assertTrue(checks._lock.acquire(blocking=False))  # the lock was released
        checks._lock.release()


class ScheduleTests(unittest.TestCase):
    def schedule(self, **env):
        with mock.patch.dict(os.environ, env, clear=False):
            return checks._schedule()

    def test_parse(self):
        self.assertEqual(self.schedule(CHECK_TIME="04:30", CHECK_DAY=""), (4, 30, None))
        self.assertEqual(self.schedule(CHECK_TIME=" 23:05 ", CHECK_DAY="Sunday"), (23, 5, 6))
        with self.assertLogs("check", "ERROR"):
            self.assertEqual(self.schedule(CHECK_TIME="25:00", CHECK_DAY=""), (6, 0, None))
        with self.assertLogs("check", "ERROR"):
            self.assertEqual(self.schedule(CHECK_TIME="7", CHECK_DAY="xyz"), (6, 0, None))

    def at(self, hour, minute, weekday):
        interval = timedelta(days=1 if weekday is None else 7)
        return mock.patch.multiple(checks, HOUR=hour, MINUTE=minute, WEEKDAY=weekday, INTERVAL=interval)

    def test_daily(self):
        with self.at(6, 0, None):
            self.assertEqual(checks.schedule_text(), "daily at 06:00")
            before = datetime(2026, 12, 11, 5, 59, tzinfo=TZ)   # a Friday
            self.assertEqual(checks.next_check(before), datetime(2026, 12, 11, 6, 0, tzinfo=TZ))
            exactly = datetime(2026, 12, 11, 6, 0, tzinfo=TZ)
            self.assertEqual(checks.next_check(exactly), datetime(2026, 12, 12, 6, 0, tzinfo=TZ))

    def test_weekly(self):
        with self.at(3, 15, 0):  # Mondays
            self.assertEqual(checks.schedule_text(), "every Mon at 03:15")
            friday = datetime(2026, 12, 11, 12, 0, tzinfo=TZ)
            self.assertEqual(checks.next_check(friday), datetime(2026, 12, 14, 3, 15, tzinfo=TZ))
            monday_late = datetime(2026, 12, 14, 4, 0, tzinfo=TZ)
            self.assertEqual(checks.next_check(monday_late), datetime(2026, 12, 21, 3, 15, tzinfo=TZ))

    def test_scheduler_catches_up_when_overdue(self):
        class Stop(Exception):
            pass

        old = (checks.now() - timedelta(days=3)).isoformat()
        with mock.patch.dict(store.data, {"last_check": old}), \
                mock.patch.object(checks.time, "sleep") as sleep, \
                mock.patch.object(checks, "run_check") as run, \
                mock.patch.object(checks, "next_check", side_effect=Stop):
            with self.assertRaises(Stop):
                checks.scheduler()
        sleep.assert_called_once_with(20)
        run.assert_called_once_with()

    def test_scheduler_no_catch_up_when_recent(self):
        class Stop(Exception):
            pass

        recent = checks.now().isoformat()
        with mock.patch.dict(store.data, {"last_check": recent}), \
                mock.patch.object(checks, "run_check") as run, \
                mock.patch.object(checks, "next_check", side_effect=Stop):
            with self.assertRaises(Stop):
                checks.scheduler()
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
