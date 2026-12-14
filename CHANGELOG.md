# Changelog

## 0.4.0 (unreleased)

### Security

- Proxy passwords are stored as salted scrypt hashes. Old unsalted SHA-256 hashes still work and
  are upgraded to scrypt after the next successful proxy login.
- The toolbar API refuses requests whose `Host` is not one of this machine's names (DNS-rebinding
  protection). Extra names can be allowed with `PHONECODEX_ALLOWED_HOSTS`.
- The API and proxy only answer their own origins; cross-site requests get `403`.
- Auth fails closed: a password without a user name uses `phonecodex`, and a Cloudflare-mode proxy
  will not start without a password.

### Fixed

- Session files with keys from a newer version no longer crash the CLI.
- Cloudflare ingress rules are matched by exact hostname and kept before the catch-all rule.
- Installers work on PEP 668 systems and without Tailscale's package repository.
- `verify` probes the API on the session's bind host.

### Tooling

- ruff lint and format, mypy `--strict`, pytest with coverage, GitHub Actions CI with a real
  tmux/ttyd round trip, Dependabot, issue and PR templates.
