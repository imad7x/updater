"""Unit tests for the pure helpers in dockerops.py (no docker daemon, subprocess mocked)."""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import dockerops  # noqa: E402


def target(**extra):
    base = {"project": "apps", "working_dir": "/docker/apps", "config_files": [], "env_files": []}
    base.update(extra)
    return base


class SplitTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(dockerops._split(""), [])

    def test_drops_empty_parts(self):
        self.assertEqual(dockerops._split("a.yaml,,b.yaml,"), ["a.yaml", "b.yaml"])


class DescribeTest(unittest.TestCase):
    def test_full(self):
        container = {
            "Name": "/web", "Id": "c1", "Image": "sha256:img",
            "Config": {"Image": "nginx:1", "Labels": {
                "com.docker.compose.project": "apps",
                "com.docker.compose.service": "web",
                "com.docker.compose.project.working_dir": "/docker/apps",
                "com.docker.compose.project.config_files": "/docker/apps/compose.yaml,/docker/apps/extra.yaml",
                "com.docker.compose.project.environment_file": "/docker/apps/.env",
                "com.docker.compose.config-hash": "abc",
            }},
        }
        image = {"RepoDigests": ["nginx@sha256:d"], "Config": {"Labels": {"v": "1"}}, "Created": "2026-01-01"}
        facts = dockerops._describe(container, image)
        self.assertEqual(facts["name"], "web")
        self.assertEqual(facts["ref"], "nginx:1")
        self.assertEqual(facts["image_id"], "sha256:img")
        self.assertEqual(facts["image_repo_digests"], ["nginx@sha256:d"])
        self.assertEqual(facts["image_labels"], {"v": "1"})
        self.assertEqual(facts["project"], "apps")
        self.assertEqual(facts["service"], "web")
        self.assertEqual(facts["config_files"], ["/docker/apps/compose.yaml", "/docker/apps/extra.yaml"])
        self.assertEqual(facts["env_files"], ["/docker/apps/.env"])
        self.assertEqual(facts["config_hash"], "abc")

    def test_no_labels_no_image(self):
        container = {"Name": "/solo", "Id": "c2", "Image": "sha256:x",
                     "Config": {"Image": "busybox", "Labels": None}}
        facts = dockerops._describe(container, {})
        self.assertEqual(facts["project"], "")
        self.assertEqual(facts["config_files"], [])
        self.assertEqual(facts["image_repo_digests"], [])
        self.assertEqual(facts["image_labels"], {})
        self.assertIsNone(facts["image_created"])


class HealthBudgetTest(unittest.TestCase):
    def test_defaults(self):
        # 0 start + (3 + 1) * (30 + 30)
        self.assertEqual(dockerops._health_budget(None), 240)
        self.assertEqual(dockerops._health_budget({"Interval": 0, "Retries": 0}), 240)

    def test_custom_nanoseconds(self):
        check = {"Interval": 5e9, "Timeout": 2e9, "Retries": 2, "StartPeriod": 10e9}
        self.assertEqual(dockerops._health_budget(check), 10 + 3 * 7)


class ComposeCommandTest(unittest.TestCase):
    def test_minimal(self):
        self.assertEqual(dockerops.compose_command(target()),
                         ["docker", "compose", "--ansi", "never", "--progress", "plain",
                          "-p", "apps", "--project-directory", "/docker/apps"])

    def test_files_and_env_files_in_order(self):
        args = dockerops.compose_command(target(config_files=["a.yaml", "b.yaml"], env_files=["x.env"]))
        self.assertEqual(args[-6:], ["-f", "a.yaml", "-f", "b.yaml", "--env-file", "x.env"])


class MissingComposeFilesTest(unittest.TestCase):
    def test_lists_only_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            present = os.path.join(folder, "compose.yaml")
            open(present, "w").close()
            gone = os.path.join(folder, "gone.yaml")
            gone_env = os.path.join(folder, "gone.env")
            self.assertEqual(dockerops.missing_compose_files(
                target(config_files=[present, gone], env_files=[gone_env])), [gone, gone_env])


class RunTest(unittest.TestCase):
    def test_returns_code_and_output(self):
        done = subprocess.CompletedProcess([], 3, stdout="out\n")
        with mock.patch.object(dockerops.subprocess, "run", return_value=done) as run:
            self.assertEqual(dockerops.run(["docker", "ps"]), (3, "out\n"))
        self.assertEqual(run.call_args.args[0], ["docker", "ps"])


class StdoutTest(unittest.TestCase):
    def test_success(self):
        done = subprocess.CompletedProcess([], 0, stdout="hello", stderr="")
        with mock.patch.object(dockerops.subprocess, "run", return_value=done) as run:
            self.assertEqual(dockerops._stdout(["x"], stdin="in"), "hello")
        self.assertEqual(run.call_args.kwargs["input"], "in")

    def test_failure_uses_last_stderr_line(self):
        done = subprocess.CompletedProcess([], 1, stdout="", stderr="warn\nreal error\n")
        with mock.patch.object(dockerops.subprocess, "run", return_value=done):
            with self.assertRaisesRegex(dockerops.DockerError, "^real error$"):
                dockerops._stdout(["x"])

    def test_failure_without_stderr(self):
        done = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        with mock.patch.object(dockerops.subprocess, "run", return_value=done):
            with self.assertRaisesRegex(dockerops.DockerError, "compose config failed"):
                dockerops._stdout(["x"])

    def test_timeout(self):
        with mock.patch.object(dockerops.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(["x"], 5)):
            with self.assertRaisesRegex(dockerops.DockerError, "timed out after 5s"):
                dockerops._stdout(["x"], timeout=5)


class ConfigHashesTest(unittest.TestCase):
    def test_parses_two_column_lines(self):
        outputs = ["rendered: yaml", "web abc\ndb def\nnoise line here\n"]
        with mock.patch.object(dockerops, "_stdout", side_effect=outputs) as stdout:
            self.assertEqual(dockerops.config_hashes(target()), {"web": "abc", "db": "def"})
        self.assertEqual(stdout.call_args_list[1].kwargs["stdin"], "rendered: yaml")


if __name__ == "__main__":
    unittest.main()
