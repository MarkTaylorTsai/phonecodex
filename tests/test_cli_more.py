from __future__ import annotations

import re
import shlex
import unittest
from pathlib import Path

from helpers import ConfigDirTestCase
from phonecodex import cli
from phonecodex.config import SessionConfig, parse_env_file, read_session
from phonecodex.passwords import verify_password

ROOT = Path(__file__).resolve().parents[1]


class CliTests(ConfigDirTestCase):
    def test_verify_checks_local_api_on_loopback(self) -> None:
        session = SessionConfig(
            name="loc",
            port=7681,
            title="loc",
            tmux_session="loc",
            workdir="/",
            index_port=7680,
            mode="local",
            api_bind_host="127.0.0.1",
        )

        self.assertEqual(cli.api_check_url(session), "http://127.0.0.1:7680/mobile-toolbar.js")

    def test_cloudflare_add_saves_generated_password_to_env_file(self) -> None:
        cli.main(
            [
                "add",
                "pub",
                self.temp.name,
                "--mode",
                "cloudflare",
                "--cloudflare-hostname",
                "pcx.example.com",
                "--no-start",
                "--no-tmux",
            ]
        )

        password = parse_env_file()["PHONECODEX_AUTH_PASSWORD"]
        self.assertGreater(len(password), 20)
        self.assertTrue(verify_password(password, read_session("pub").auth_password_hash))

    def test_documented_commands_parse(self) -> None:
        parser = cli.build_parser()
        docs = [ROOT / "README.md", ROOT / "AGENTS.md", *sorted((ROOT / "docs").glob("*.md"))]
        checked = 0
        for doc in docs:
            for block in re.findall(r"```(?:bash|sh)\n(.*?)```", doc.read_text(encoding="utf-8"), re.S):
                for line in block.replace("\\\n", " ").splitlines():
                    line = line.strip()
                    if not line.startswith("phonecodex "):
                        continue
                    argv = shlex.split(line, comments=True)[1:]
                    if any(arg.isupper() or "[" in arg or "|" in arg for arg in argv):
                        continue  # reference syntax such as NAME or [--mode MODE]
                    with self.subTest(doc=doc.name, line=line):
                        try:
                            parser.parse_args(argv)
                        except SystemExit as exit_info:  # --version and --help exit 0
                            self.assertEqual(exit_info.code, 0)
                    checked += 1
        self.assertGreater(checked, 30)


if __name__ == "__main__":
    unittest.main()
