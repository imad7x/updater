"""Unit tests for notes.py: release-note lookup and flagging (no HTTP, nothing on the real /state)."""

import copy
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

os.environ["STATE_FILE"] = os.path.join(tempfile.mkdtemp(prefix="updater-test-"), "state.json")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import notes  # noqa: E402
import store  # noqa: E402


def release(tag, date="2026-01-01T00:00:00Z", body="", prerelease=False, draft=False):
    return {"tag": tag, "name": tag, "date": date, "prerelease": prerelease, "draft": draft,
            "url": None, "body": body}


def gh(tag, date="2026-01-01T00:00:00Z", body="", prerelease=False):
    """One release as the GitHub API returns it."""
    return {"tag_name": tag, "name": tag, "published_at": date, "prerelease": prerelease,
            "draft": False, "html_url": f"https://github.com/x/y/releases/{tag}", "body": body}


def version(full=None, created=None, versioned=True, source=None):
    return {"display": full, "full": full, "created": created, "versioned": versioned,
            "source": source}


class NotesCase(unittest.TestCase):
    """Fresh module state per test; no file writes and no network."""

    def setUp(self):
        self._notes, self._cache = copy.deepcopy(notes._notes), copy.deepcopy(notes._cache)
        notes._notes.clear()
        notes._cache.clear()
        notes._blocked_until = 0.0
        patches = [mock.patch.object(notes, "_save"),
                   mock.patch.object(notes, "_http", side_effect=AssertionError("no HTTP in tests"))]
        self.save, self.http = (p.start() for p in patches)
        for p in patches:
            self.addCleanup(p.stop)

    def tearDown(self):
        notes._notes.clear(); notes._notes.update(self._notes)
        notes._cache.clear(); notes._cache.update(self._cache)
        notes._blocked_until = 0.0

    def serve(self, pages):
        """Answer _http with one JSON page per call, in order."""
        self.http.side_effect = [(200, {"ETag": f'"e{i}"'}, json.dumps(p).encode())
                                 for i, p in enumerate(pages)]


class VersionKeyTests(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(notes._norm("v1.6.2-ls366"), "1.6.2-ls366")
        self.assertEqual(notes._norm("0.26.0.0+e42a525d"), "0.26.0.0")
        self.assertEqual(notes._norm(" V2.0 "), "2.0")
        self.assertEqual(notes._norm(None), "")
        self.assertEqual(notes._norm("version-1"), "version-1")  # only a leading v before a digit

    def test_vkey(self):
        self.assertEqual(notes._vkey("v1.6.2-ls366"), (1, 6, 2, 366))
        self.assertEqual(notes._vkey("2026.09.0"), (2026, 9))
        self.assertEqual(notes._vkey("0.26.0.0"), (0, 26))
        self.assertEqual(notes._vkey("latest"), ())
        self.assertLess(notes._vkey("v1.9.0"), notes._vkey("v1.10.0"))


class RepoTests(unittest.TestCase):
    def test_explicit_map(self):
        self.assertEqual(notes.repo_for({"ref": "fireflyiii/core:latest", "running": {}}),
                         "firefly-iii/firefly-iii")
        self.assertIsNone(notes.repo_for({"ref": "postgres:16", "running": {
            "source": "https://github.com/docker-library/postgres"}}))

    def test_source_label(self):
        result = {"ref": "lscr.io/linuxserver/jellyfin:latest",
                  "running": {"source": "https://github.com/linuxserver/docker-jellyfin.git"},
                  "available": {"source": None}}
        self.assertEqual(notes.repo_for(result), "linuxserver/docker-jellyfin")

    def test_available_label_wins(self):
        result = {"ref": "ghcr.io/a/b:1", "running": {"source": "https://github.com/old/repo"},
                  "available": {"source": "git@github.com:new/repo.git"}}
        self.assertEqual(notes.repo_for(result), "new/repo")

    def test_no_github(self):
        self.assertIsNone(notes.repo_for({"ref": "quay.io/x/y:1", "running": None,
                                          "available": {"source": "https://gitlab.com/x/y"}}))


class FlagTests(unittest.TestCase):
    def test_clean(self):
        line = "* **Breaking**: renamed [`FOO`](https://x.y/z) by @someone in https://github.com/a/b/pull/1"
        self.assertEqual(notes._clean(line), "Breaking: renamed FOO")
        self.assertEqual(notes._clean("- fix abcdef1234 crash ()"), "fix crash")

    def test_strong_first_deduped_and_noise_skipped(self):
        releases = [
            release("v2", body="- The FOO option is deprecated now\n- BREAKING: config moved\n"
                               "Full Changelog: v1...v2 breaking\n- breaking"),
            release("v1", body="- BREAKING: config moved\n- Action required: rerun setup\n"
                               "- Plain bug fix for the page"),
        ]
        flagged = notes._flag(releases)
        self.assertEqual([(f["tag"], f["strong"]) for f in flagged],
                         [("v2", True), ("v1", True), ("v2", False)])
        self.assertEqual(flagged[0]["line"], "BREAKING: config moved")
        self.assertEqual(flagged[1]["line"], "Action required: rerun setup")

    def test_weak_patterns(self):
        for text in ("Dropped support for Python 3.8", "New environment variable LOG_LEVEL",
                     "Removal of legacy settings page", "This no longer works on armv7"):
            self.assertTrue(notes.WEAK.search(text), text)
            self.assertFalse(notes.STRONG.search(text), text)
        self.assertFalse(notes.WEAK.search("Improve speed of the page"))

    def test_long_line_trimmed_and_none_body(self):
        flagged = notes._flag([release("v1", body="breaking " + "x" * 400), release("v0", body=None)])
        self.assertEqual(len(flagged), 1)
        self.assertEqual(len(flagged[0]["line"]), 240)


class PlaceTests(unittest.TestCase):
    RELEASES = [release("v1.3.0", "2026-03-01T00:00:00Z"), release("v1.2.0", "2026-02-01T00:00:00Z"),
                release("v1.1.0", "2026-01-01T00:00:00Z"), release("v1.0.0", "2025-12-01T00:00:00Z")]

    def test_by_version(self):
        where = notes._place(self.RELEASES, version("1.1.0"), version("v1.3.0"))
        self.assertEqual((where["lo"], where["hi"], where["lo_found"], where["how"]),
                         ((1, 1), (1, 3), True, "by version"))

    def test_by_build_date_with_slack(self):
        # Built 3 h before v1.2.0 was published: still counts as v1.2.0 (SLACK is 6 h).
        running = version(created="2026-01-31T21:00:00Z", versioned=False)
        available = version(created="2026-03-02T00:00:00Z", versioned=False)
        where = notes._place(self.RELEASES, running, available)
        self.assertEqual((where["lo"], where["hi"], where["how"]), ((1, 2), (1, 3), "by build date"))

    def test_unplaceable(self):
        where = notes._place(self.RELEASES, version(created="2020-01-01T00:00:00Z", versioned=False),
                             version("9.9.9"))
        self.assertIsNone(where["lo"])
        self.assertEqual(where["hi"], (9, 9, 9))
        self.assertFalse(where["lo_found"])

    def test_in_range_skips_drafts_and_prereleases(self):
        where = {"lo": (1, 0), "hi": (1, 3), "lo_date": None, "prerelease": False}
        self.assertTrue(notes._in_range(release("v1.2.0"), where))
        self.assertFalse(notes._in_range(release("v1.0.0"), where))
        self.assertFalse(notes._in_range(release("v1.4.0"), where))
        self.assertFalse(notes._in_range(release("v1.2.1", prerelease=True), where))
        self.assertFalse(notes._in_range(release("v1.2.2", draft=True), where))
        self.assertFalse(notes._in_range(release("nightly"), where))
        self.assertTrue(notes._in_range(release("v1.2.1", prerelease=True), where | {"prerelease": True}))

    def test_in_range_by_date_when_no_lower_key(self):
        where = {"lo": None, "hi": (1, 3), "prerelease": False,
                 "lo_date": datetime(2026, 1, 15, tzinfo=timezone.utc)}
        self.assertTrue(notes._in_range(release("v1.2.0", "2026-02-01T00:00:00Z"), where))
        self.assertFalse(notes._in_range(release("v1.1.0", "2026-01-01T00:00:00Z"), where))

    def test_listed(self):
        self.assertTrue(notes._listed(self.RELEASES, version("1.2")))
        self.assertFalse(notes._listed(self.RELEASES, version("1.4.0")))
        self.assertTrue(notes._listed([], version(versioned=False)))


class BuildTests(NotesCase):
    def result(self, running, available, ref="ghcr.io/acme/app:latest"):
        running["source"] = running.get("source") or "https://github.com/acme/app"
        return {"name": "app", "ref": ref, "status": "update", "running": running, "available": available}

    def test_by_version(self):
        self.serve([[gh("v1.3.0", body="- BREAKING: drop X\n- deprecated flag --y"),
                     gh("v1.2.1-rc1", prerelease=True, body="breaking rc"),
                     gh("v1.2.0", body="- New: environment variable FOO"),
                     gh("v1.1.0")]])
        notes_ = notes._build(self.result(version("1.1.0"), version("v1.3.0")))
        self.assertEqual(notes_["state"], "ok")
        self.assertEqual(notes_["repo"], "acme/app")
        self.assertEqual(notes_["url"], "https://github.com/acme/app/releases")
        self.assertEqual(notes_["range"], "1.1.0 → v1.3.0")
        self.assertEqual(notes_["how"], "by version")
        self.assertEqual([r["tag"] for r in notes_["releases"]], ["v1.3.0", "v1.2.0"])
        self.assertEqual(notes_["count"], 2)
        self.assertTrue(notes_["strong"])
        self.assertEqual(notes_["flag_count"], 3)
        self.assertEqual(self.http.call_count, 1)
        url, headers = self.http.call_args.args
        self.assertIn("/repos/acme/app/releases?per_page=100&page=1", url)
        self.assertNotIn("If-None-Match", headers)

    def test_by_build_date_names_matched_tags(self):
        self.serve([[gh("2026.3.0", "2026-03-01T00:00:00Z"), gh("2026.2.0", "2026-02-01T00:00:00Z"),
                     gh("2026.1.0", "2026-01-01T00:00:00Z")]])
        running = version(created="2026-01-10T00:00:00Z", versioned=False)
        available = version(created="2026-03-05T00:00:00Z", versioned=False)
        built = notes._build(self.result(running, available))
        self.assertEqual(built["range"], "2026.1.0 → 2026.3.0")
        self.assertEqual(built["how"], "by build date")
        self.assertEqual(built["count"], 2)
        self.assertFalse(built["strong"])

    def test_rebuild_is_empty(self):
        self.serve([[gh("v1.1.0"), gh("v1.0.0")]])
        built = notes._build(self.result(version("1.1.0"), version("1.1.0")))
        self.assertEqual(built["state"], "empty")
        self.assertEqual(built["count"], 0)

    def test_no_repo_and_unknown_new_version(self):
        self.assertEqual(notes._build({"ref": "postgres:16", "running": {}, "available": {}})["state"], "none")
        built = notes._build(self.result(version("1.0"), {}))
        self.assertEqual((built["state"], built["message"]), ("error", "the new image's version is unknown"))

    def test_new_version_not_found(self):
        self.serve([[gh("v1.1.0"), gh("v1.0.0")]])
        built = notes._build(self.result(version("1.0.0"), version("2.0.0")))
        self.assertEqual(built["state"], "error")
        self.assertIn("new version", built["message"])

    def test_pages_until_running_found(self):
        first = [gh(f"v2.{n}.0") for n in range(100, 0, -1)]  # a full page without 1.x
        self.serve([first, [gh("v1.5.0"), gh("v1.4.0")]])
        built = notes._build(self.result(version("1.4.0"), version("2.100.0")))
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(built["count"], 101)  # 100 v2.x plus v1.5.0
        self.assertEqual(len(built["releases"]), notes.MAX_RELEASES)
        self.assertEqual(built["releases"][0]["tag"], "v2.100.0")


class FetchTests(NotesCase):
    URL = f"{notes.API}/repos/acme/app/releases?per_page=100&page=1"

    def cache(self, age=timedelta(0), etag='"old"', releases=None):
        notes._cache[self.URL] = {"etag": etag, "releases": releases or [release("v1.0.0")],
                                  "fetched": (notes._now() - age).isoformat(timespec="seconds")}

    def test_fresh_cache_used_without_asking(self):
        self.cache()
        self.assertEqual(notes._releases("acme/app", 1, version("1.0.0"))[0]["tag"], "v1.0.0")
        self.http.assert_not_called()

    def test_fresh_cache_missing_new_version_asks_with_etag(self):
        self.cache()
        self.http.side_effect = [(304, {}, b"")]
        self.assertEqual(notes._releases("acme/app", 1, version("1.1.0"))[0]["tag"], "v1.0.0")
        self.assertEqual(self.http.call_args.args[1]["If-None-Match"], '"old"')
        self.assertEqual(notes._cache[self.URL]["etag"], '"old"')
        self.save.assert_called_once_with(notes.CACHE_PATH, notes._cache)

    def test_stale_cache_replaced(self):
        self.cache(age=timedelta(hours=7))
        self.http.side_effect = [(200, {"ETag": '"new"'}, json.dumps([gh("v1.1.0", body="x" * 30000)]).encode())]
        got = notes._releases("acme/app", 1, version("1.0.0"))
        self.assertEqual(got[0]["tag"], "v1.1.0")
        self.assertEqual(len(got[0]["body"]), notes.MAX_BODY)
        self.assertEqual(notes._cache[self.URL]["etag"], '"new"')

    def test_rate_limit(self):
        reset = time.time() + 600
        self.http.side_effect = [(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}, b"")]
        with self.assertRaisesRegex(notes.NotesError, "rate limit"):
            notes._releases("acme/app", 1, version("1.0.0"))
        self.assertEqual(notes._blocked_until, reset)
        # While blocked: a stale cache is still served, and GitHub is not asked.
        self.cache(age=timedelta(days=2))
        self.assertEqual(notes._releases("acme/app", 1, version("1.0.0"))[0]["tag"], "v1.0.0")
        self.assertEqual(self.http.call_count, 1)

    def test_errors(self):
        self.http.side_effect = [(404, {}, b""), (500, {}, b"")]
        with self.assertRaisesRegex(notes.NotesError, "no releases"):
            notes._releases("acme/app", 1, version("1.0.0"))
        with self.assertRaisesRegex(notes.NotesError, "HTTP 500"):
            notes._releases("acme/app", 1, version("1.0.0"))


class HttpTests(unittest.TestCase):
    def test_network_error_retries_once_then_notes_error(self):
        with mock.patch.object(notes.urllib.request, "urlopen", side_effect=OSError("refused")) as urlopen, \
                mock.patch.object(notes.time, "sleep") as sleep:
            with self.assertRaisesRegex(notes.NotesError, "cannot reach GitHub"):
                notes._http("https://api.github.com/x", {})
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once()


class RefreshTests(NotesCase):
    def setUp(self):
        super().setUp()
        self._store = copy.deepcopy(store.data)

    def tearDown(self):
        store.data.clear()
        store.data.update(self._store)
        super().tearDown()

    def test_refresh_builds_pending_and_forgets_others(self):
        notes._notes["gone"] = {"state": "ok"}
        store.data["containers"] = {
            "app": {"name": "app", "ref": "ghcr.io/acme/app:1", "status": "update",
                    "running": version("1.0", source="https://github.com/acme/app"),
                    "available": version("1.1")},
            "db": {"name": "db", "ref": "postgres:16", "status": "ok", "running": {}, "available": None},
            "boom": {"name": "boom", "ref": "ghcr.io/b/b:1", "status": "restart",
                     "running": version("1", source="https://github.com/b/b"), "available": version("2")},
        }
        built = {"state": "ok", "count": 1, "range": "1.0 → 1.1", "flag_count": 0}

        def fake_build(result):
            if result["name"] == "boom":
                raise notes.NotesError("GitHub answered HTTP 502")
            return dict(built)

        with mock.patch.object(notes, "_build", side_effect=fake_build) as build:
            notes._refresh()
            self.assertEqual(set(notes._notes), {"app", "boom"})
            self.assertEqual(notes._notes["boom"], notes._notes["boom"] | {
                "state": "error", "message": "GitHub answered HTTP 502", "repo": None})
            self.assertEqual(notes._notes["app"]["key"], "ghcr.io/acme/app:1|1.0|None|1.1|None")
            self.save.assert_called_with(notes.NOTES_PATH, notes._notes)
            self.assertEqual(build.call_count, 2)

            # Unchanged and recent: not rebuilt; the error one is retried.
            notes._refresh()
            self.assertEqual(build.call_count, 3)
            self.assertEqual(build.call_args.args[0]["name"], "boom")

        self.assertEqual(notes.brief("app")["range"], "1.0 → 1.1")
        self.assertEqual(notes.brief("app")["flagged"], [])
        self.assertIsNone(notes.brief("db"))
        copy_ = notes.full("app")
        copy_["state"] = "changed"
        self.assertEqual(notes._notes["app"]["state"], "ok")


if __name__ == "__main__":
    unittest.main()
