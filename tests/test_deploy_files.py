from __future__ import annotations

import plistlib
import unittest
from pathlib import Path

from helpers import ConfigDirTestCase

from phonecodex.deploy import patch_cloudflared_config
from phonecodex.services import launchd_plist_text, systemd_unit_text


class DeploymentFileTests(ConfigDirTestCase):
    def test_cloudflared_patch_does_not_confuse_hostname_prefixes(self) -> None:
        path = Path(self.temp.name) / "config.yml"
        path.write_text(
            "ingress:\n  - hostname: aa.example.com\n    service: http://127.0.0.1:1\n"
            "  - service: http_status:404\n",
            encoding="utf-8",
        )

        patch_cloudflared_config(path, "a.example.com", "http://127.0.0.1:9")

        text = path.read_text(encoding="utf-8")
        self.assertIn("- hostname: a.example.com\n    service: http://127.0.0.1:9", text)
        self.assertIn("service: http://127.0.0.1:1", text)
        self.assertTrue(text.rstrip().endswith("- service: http_status:404"))

    def test_cloudflared_patch_updates_rule_in_place_and_keeps_other_keys(self) -> None:
        path = Path(self.temp.name) / "config.yml"
        path.write_text(
            "tunnel: t\ningress:\n- hostname: a.example.com\n  path: /x\n  service: http://127.0.0.1:1\n"
            "originRequest:\n  noTLSVerify: true\n",
            encoding="utf-8",
        )

        patch_cloudflared_config(path, "a.example.com", "http://127.0.0.1:9")
        patch_cloudflared_config(path, "a.example.com", "http://127.0.0.1:9")

        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "tunnel: t\ningress:\n- hostname: a.example.com\n  path: /x\n  service: http://127.0.0.1:9\n"
            "- service: http_status:404\noriginRequest:\n  noTLSVerify: true\n",
        )

    def test_systemd_unit_quotes_paths_with_spaces(self) -> None:
        text = systemd_unit_text(
            "PhoneCodex (%i)",
            ["/opt/my python/bin/python3", "-m", "phonecodex", "run-session", "%i"],
            "/usr/bin:/bin",
            Path("/home/a b/.config/phonecodex/env"),
        )

        self.assertIn('ExecStart="/opt/my python/bin/python3" -m phonecodex run-session %i', text)
        self.assertIn('Environment="PHONECODEX_ENV_FILE=/home/a b/.config/phonecodex/env"', text)

    def test_launchd_plist_is_valid_xml_with_special_characters(self) -> None:
        text = launchd_plist_text(
            "com.phonecodex.session.demo",
            ["/Users/R&D/python3", "-m", "phonecodex"],
            "session-demo",
            Path("/tmp/logs <x>"),
            "/usr/bin:/bin",
            Path("/Users/R&D/env"),
        )

        data = plistlib.loads(text.encode("utf-8"))
        self.assertEqual(data["ProgramArguments"][0], "/Users/R&D/python3")
        self.assertEqual(data["EnvironmentVariables"]["PHONECODEX_ENV_FILE"], "/Users/R&D/env")


if __name__ == "__main__":
    unittest.main()
