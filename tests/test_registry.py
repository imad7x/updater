"""Unit tests for registry.parse_ref and registry._platform_digest (no network)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import registry  # noqa: E402


class ParseRefTests(unittest.TestCase):
    def check(self, ref, reg, api, repo, tag, digest=None):
        parsed = registry.parse_ref(ref)
        self.assertEqual(
            (parsed.registry, parsed.api_host, parsed.repository, parsed.tag, parsed.digest),
            (reg, api, repo, tag, digest),
        )

    def test_official_image(self):
        self.check("postgres", "docker.io", "registry-1.docker.io", "library/postgres", "latest")

    def test_official_image_with_tag(self):
        self.check("postgres:16-alpine", "docker.io", "registry-1.docker.io", "library/postgres", "16-alpine")

    def test_hub_user_image(self):
        self.check("grafana/grafana:11.0.0", "docker.io", "registry-1.docker.io", "grafana/grafana", "11.0.0")

    def test_other_registry(self):
        self.check("lscr.io/linuxserver/jellyfin:latest", "lscr.io", "lscr.io", "linuxserver/jellyfin", "latest")

    def test_ghcr_without_tag(self):
        self.check("ghcr.io/owner/app", "ghcr.io", "ghcr.io", "owner/app", "latest")

    def test_registry_with_port(self):
        self.check("registry.local:5000/app", "registry.local:5000", "registry.local:5000", "app", "latest")

    def test_registry_with_port_and_tag(self):
        self.check("registry.local:5000/team/app:1.2", "registry.local:5000", "registry.local:5000", "team/app", "1.2")

    def test_localhost(self):
        self.check("localhost/app:dev", "localhost", "localhost", "app", "dev")

    def test_docker_io_aliases(self):
        for host in ("docker.io", "index.docker.io", "registry-1.docker.io"):
            self.check(f"{host}/alpine:3.20", "docker.io", "registry-1.docker.io", "library/alpine", "3.20")

    def test_digest_pinned(self):
        digest = "sha256:" + "a" * 64
        self.check(f"nginx:1.27@{digest}", "docker.io", "registry-1.docker.io", "library/nginx", "1.27", digest)

    def test_digest_without_tag(self):
        digest = "sha256:" + "b" * 64
        self.check(f"ghcr.io/o/a@{digest}", "ghcr.io", "ghcr.io", "o/a", "latest", digest)

    def test_key(self):
        self.assertEqual(registry.parse_ref("redis:7").key, ("registry-1.docker.io", "library/redis", "7"))
        self.assertEqual(registry.parse_ref("redis:7").key, registry.parse_ref("docker.io/library/redis:7").key)


class PlatformDigestTests(unittest.TestCase):
    INDEX = {"manifests": [
        {"digest": "sha256:att", "platform": {"os": "unknown", "architecture": "unknown"}},
        {"digest": "sha256:arm", "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}},
        {"digest": "sha256:amd", "platform": {"os": "linux", "architecture": "amd64"}},
        {"digest": "sha256:win", "platform": {"os": "windows", "architecture": "amd64"}},
    ]}

    def test_picks_linux_arch(self):
        self.assertEqual(registry._platform_digest(self.INDEX, "amd64"), "sha256:amd")
        self.assertEqual(registry._platform_digest(self.INDEX, "arm64"), "sha256:arm")

    def test_missing_arch_raises(self):
        with self.assertRaises(registry.RegistryError) as caught:
            registry._platform_digest(self.INDEX, "s390x")
        self.assertIn("linux/s390x", str(caught.exception))

    def test_entries_without_platform_skipped(self):
        index = {"manifests": [{"digest": "sha256:x"}, {"digest": "sha256:y", "platform": None},
                               {"digest": "sha256:z", "platform": {"os": "linux", "architecture": "amd64"}}]}
        self.assertEqual(registry._platform_digest(index, "amd64"), "sha256:z")

    def test_empty_index_raises(self):
        with self.assertRaises(registry.RegistryError):
            registry._platform_digest({}, "amd64")


if __name__ == "__main__":
    unittest.main()
