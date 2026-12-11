"""Unit tests for app/versions.py (pure functions, no network, no docker)."""

import os
import sys
import unittest

os.environ.setdefault("TZ", "Asia/Kolkata")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import versions  # noqa: E402
from versions import LOCAL_TZ  # noqa: E402


class CleanTests(unittest.TestCase):
    def test_drops_leading_v(self):
        self.assertEqual(versions.clean("v3.5.0"), "3.5.0")

    def test_keeps_v_not_followed_by_digit(self):
        self.assertEqual(versions.clean("version"), "version")

    def test_linuxserver_suffix(self):
        self.assertEqual(versions.clean("12.0ubu2604-ls48"), "12.0")

    def test_debian_suffix(self):
        self.assertEqual(versions.clean("5.1deb12-ls3"), "5.1")

    def test_alpine_release(self):
        self.assertEqual(versions.clean("1.6.0-r1-ls12"), "1.6.0")

    def test_semver_build_metadata(self):
        self.assertEqual(versions.clean("0.25.1.0+7961741"), "0.25.1.0")

    def test_plain_version_unchanged(self):
        self.assertEqual(versions.clean("2.4.1"), "2.4.1")

    def test_never_empty(self):
        self.assertEqual(versions.clean("+abc"), "+abc")


class LinuxserverVersionTests(unittest.TestCase):
    def test_none(self):
        self.assertIsNone(versions._linuxserver_version(None))
        self.assertIsNone(versions._linuxserver_version(""))

    def test_full_label(self):
        label = "Linuxserver.io version:- 12.0ubu2604-ls48 Build-date:- 2026-09-08T02:30:49+00:00"
        self.assertEqual(versions._linuxserver_version(label), "12.0ubu2604-ls48")

    def test_without_build_date(self):
        self.assertEqual(versions._linuxserver_version("Linuxserver.io version:- 1.2.3-ls4"), "1.2.3-ls4")

    def test_other_text_passes_through(self):
        self.assertEqual(versions._linuxserver_version("custom-7"), "custom-7")


class ParseTimeTests(unittest.TestCase):
    def test_empty(self):
        self.assertIsNone(versions.parse_time(None))
        self.assertIsNone(versions.parse_time(""))

    def test_nanoseconds_and_z(self):
        moment = versions.parse_time("2026-09-08T02:30:49.63347746Z")
        self.assertEqual(moment.utcoffset().total_seconds(), 0)
        self.assertEqual(moment.microsecond, 633477)
        self.assertEqual((moment.hour, moment.minute, moment.second), (2, 30, 49))

    def test_naive_gets_local_zone(self):
        moment = versions.parse_time("2026-09-08T10:00:00")
        self.assertIs(moment.tzinfo, LOCAL_TZ)

    def test_garbage(self):
        self.assertIsNone(versions.parse_time("not a time"))


class LocalDateTests(unittest.TestCase):
    def test_none(self):
        self.assertIsNone(versions.local_date(None))

    def test_converts_to_local_zone(self):
        # 23:30 UTC is already the next day in a zone ahead of UTC, the same day otherwise.
        utc = versions.parse_time("2026-09-08T23:30:00Z")
        expected = utc.astimezone(LOCAL_TZ).strftime("%Y-%m-%d")
        self.assertEqual(versions.local_date("2026-09-08T23:30:00Z"), expected)

    def test_midday_is_same_day(self):
        self.assertEqual(versions.local_date("2026-09-08T12:00:00Z"), "2026-09-08")


class VersionInfoTests(unittest.TestCase):
    CREATED = "2026-09-08T12:00:00Z"

    def test_oci_label_wins(self):
        info = versions.version_info({
            "org.opencontainers.image.version": " v1.2.3 ",
            "build_version": "Linuxserver.io version:- 9.9-ls1",
            "org.label-schema.version": "8.8",
            "org.opencontainers.image.source": "https://github.com/x/y",
        }, self.CREATED)
        self.assertEqual(info["display"], "1.2.3")
        self.assertEqual(info["full"], "v1.2.3")
        self.assertTrue(info["versioned"])
        self.assertEqual(info["date"], "2026-09-08")
        self.assertEqual(info["created"], self.CREATED)
        self.assertEqual(info["source"], "https://github.com/x/y")

    def test_linuxserver_label_second(self):
        info = versions.version_info({
            "build_version": "Linuxserver.io version:- 12.0ubu2604-ls48 Build-date:- 2026-09-08",
            "org.label-schema.version": "8.8",
        }, self.CREATED)
        self.assertEqual(info["display"], "12.0")
        self.assertEqual(info["full"], "12.0ubu2604-ls48")

    def test_label_schema_third_and_vcs_source(self):
        info = versions.version_info({
            "org.label-schema.version": "4.5",
            "org.label-schema.vcs-url": "https://example.org/repo",
        }, self.CREATED)
        self.assertEqual(info["display"], "4.5")
        self.assertEqual(info["source"], "https://example.org/repo")

    def test_no_label_uses_date(self):
        info = versions.version_info(None, self.CREATED)
        self.assertEqual(info["display"], "2026-09-08")
        self.assertEqual(info["full"], "built 2026-09-08")
        self.assertFalse(info["versioned"])
        self.assertIsNone(info["source"])

    def test_nothing_at_all(self):
        info = versions.version_info({}, None)
        self.assertEqual(info["display"], "unknown")
        self.assertEqual(info["full"], "")
        self.assertIsNone(info["date"])


class AvailableTextTests(unittest.TestCase):
    def test_none_available(self):
        self.assertIsNone(versions.available_text({"display": "1.0"}, None))

    def test_new_version(self):
        self.assertEqual(versions.available_text({"display": "1.0"}, {"display": "1.1", "date": "2026-09-15"}), "1.1")

    def test_same_version_new_build(self):
        text = versions.available_text({"display": "12.0"}, {"display": "12.0", "date": "2026-09-15"})
        self.assertEqual(text, "12.0 · new build 2026-09-15")

    def test_date_only_new_build(self):
        text = versions.available_text({"display": "2026-09-15"}, {"display": "2026-09-15", "date": "2026-09-15"})
        self.assertEqual(text, "new build 2026-09-15")

    def test_same_version_no_date(self):
        self.assertEqual(versions.available_text({"display": "1.0"}, {"display": "1.0", "date": None}), "1.0")

    def test_no_running(self):
        self.assertEqual(versions.available_text(None, {"display": "1.0", "date": "2026-09-15"}), "1.0")


if __name__ == "__main__":
    unittest.main()
