from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape


def systemd_quote(arg: str) -> str:
    """Quote one ExecStart argument for systemd; systemd specifiers like %i stay live."""

    if arg and not any(char in arg for char in ' \t"\'\\;$'):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
    return f'"{escaped}"'


def systemd_env_value(value: str | Path) -> str:
    text = str(value)
    if any(char in text for char in ' \t"\\'):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


def systemd_unit_text(name: str, exec_args: list[str], service_path: str, env_file: Path) -> str:
    quoted = " ".join(systemd_quote(arg) for arg in exec_args)
    return f"""[Unit]
Description={name}
After=default.target

[Service]
Type=simple
Environment={systemd_env_value("PATH=" + service_path)}
Environment={systemd_env_value(f"PHONECODEX_ENV_FILE={env_file}")}
EnvironmentFile=-{env_file}
ExecStart={quoted}
Restart=on-failure
RestartSec=2s

[Install]
WantedBy=default.target
"""


def launchd_plist_text(
    label: str,
    args: list[str],
    log_name: str,
    log_dir: Path,
    service_path: str,
    env_file: Path,
) -> str:
    args_xml = "\n".join(f"    <string>{escape(arg)}</string>" for arg in args)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{escape(label)}</string>
  <key>ProgramArguments</key>
  <array>
{args_xml}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{escape(service_path)}</string>
    <key>PHONECODEX_ENV_FILE</key>
    <string>{escape(str(env_file))}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{escape(str(log_dir / (log_name + ".out.log")))}</string>
  <key>StandardErrorPath</key>
  <string>{escape(str(log_dir / (log_name + ".err.log")))}</string>
</dict>
</plist>
"""
