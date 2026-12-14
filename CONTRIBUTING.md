# Contributing

## Set up

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e '.[dev]'
```

For the full round trip you also need `tmux` and `ttyd` (`phonecodex verify --local-test`).

## Before you open a pull request

```bash
make check     # ruff lint + format check, mypy --strict, pytest
make format    # apply ruff formatting
```

- Keep changes focused and add tests. Security-relevant code (`proxy.py`, `server.py`,
  `passwords.py`) needs a test for the new rule and for the case it must refuse.
- Update the README and `docs/` when commands, flags or security behaviour change.
  A test checks that every `phonecodex ...` command in the docs still parses.
- Never commit `~/.config/phonecodex/env`, session files, passwords or tunnel credentials.

## Commit messages

Use short, imperative subjects, e.g. `fix(proxy): reject cross-site WebSocket upgrades`.
