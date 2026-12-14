from __future__ import annotations

import os
import socket
import tempfile
import unittest


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class ConfigDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.saved_env = {
            key: os.environ.get(key)
            for key in (
                "PHONECODEX_CONFIG_DIR",
                "PHONECODEX_ENV_FILE",
                "PHONECODEX_AUTH_USER",
                "PHONECODEX_AUTH_PASSWORD",
            )
        }
        for key in self.saved_env:
            os.environ.pop(key, None)
        os.environ["PHONECODEX_CONFIG_DIR"] = self.temp.name

    def tearDown(self) -> None:
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()
