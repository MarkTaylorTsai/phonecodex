from __future__ import annotations

from pathlib import Path

FALLBACK_SERVICE = "http_status:404"


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _item_body(line: str) -> str:
    """Return a list item's content without its leading dash, e.g. 'hostname: x'."""

    stripped = line.strip()
    return stripped[1:].strip() if stripped.startswith("-") else stripped


def _yaml_value(text: str, key: str) -> str | None:
    prefix = f"{key}:"
    if not text.startswith(prefix):
        return None
    return text[len(prefix) :].strip().strip("\"'")


def _ingress_block(lines: list[str]) -> tuple[int, int] | None:
    """Return (start, end) line indexes of the ingress list, end exclusive."""

    for idx, line in enumerate(lines):
        if line.rstrip() == "ingress:":
            end = idx + 1
            while end < len(lines):
                current = lines[end]
                stripped = current.strip()
                if stripped and not current[0].isspace() and not stripped.startswith(("-", "#")):
                    break
                end += 1
            while end > idx + 1 and not lines[end - 1].strip():
                end -= 1
            return idx, end
    return None


def _list_indent(lines: list[str], start: int, end: int) -> str:
    for line in lines[start + 1 : end]:
        if line.lstrip().startswith("-"):
            return _indent(line)
    return "  "


def _fallback_index(lines: list[str], start: int, end: int) -> int | None:
    for idx in range(start + 1, end):
        line = lines[idx]
        if line.lstrip().startswith("-") and _yaml_value(_item_body(line), "service") == FALLBACK_SERVICE:
            return idx
    return None


def _ensure_fallback(lines: list[str]) -> None:
    block = _ingress_block(lines)
    if block is None:
        return
    start, end = block
    if _fallback_index(lines, start, end) is None:
        lines.insert(end, f"{_list_indent(lines, start, end)}- service: {FALLBACK_SERVICE}")


def patch_cloudflared_config(path: Path, hostname: str, service_url: str) -> None:
    """Add or update the ingress rule for ``hostname`` in a cloudflared config.

    The catch-all ``http_status:404`` rule is kept last, as cloudflared requires.
    Other keys and rules are left untouched.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = existing.splitlines()

    for idx, line in enumerate(lines):
        if line.lstrip().startswith("-") and _yaml_value(_item_body(line), "hostname") == hostname:
            dash_indent = len(_indent(line))
            key_indent = " " * (len(line) - len(line.lstrip("- ")))
            end = idx + 1
            while end < len(lines):
                current = lines[end]
                if current.strip() and (len(_indent(current)) <= dash_indent or current.lstrip().startswith("-")):
                    break
                end += 1
            for offset in range(idx + 1, end):
                if _yaml_value(lines[offset].strip(), "service") is not None:
                    lines[offset] = f"{_indent(lines[offset])}service: {service_url}"
                    break
            else:
                lines.insert(idx + 1, f"{key_indent}service: {service_url}")
            _ensure_fallback(lines)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return

    block = _ingress_block(lines)
    if block is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.append("ingress:")
        block = (len(lines) - 1, len(lines))
    start, end = block

    dash_indent = _list_indent(lines, start, end)
    rule = [f"{dash_indent}- hostname: {hostname}", f"{dash_indent}  service: {service_url}"]

    fallback_at = _fallback_index(lines, start, end)
    if fallback_at is not None:
        lines[fallback_at:fallback_at] = rule
    else:
        lines[end:end] = [*rule, f"{dash_indent}- service: {FALLBACK_SERVICE}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def multi_session_name(prefix: str, number: int) -> str:
    return prefix if number == 1 else f"{prefix}-{number}"


def hostname_for_session(pattern: str, base_hostname: str, number: int) -> str:
    if pattern:
        return pattern.format(n=number)
    if number == 1:
        return base_hostname
    stem, dot, suffix = base_hostname.partition(".")
    if not dot:
        return f"{base_hostname}-{number}"
    return f"{stem}{number}.{suffix}"
