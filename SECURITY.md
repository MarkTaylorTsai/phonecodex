# Security policy

PhoneCodex gives a browser access to a terminal, so security reports are taken seriously.

## Supported versions

Only the latest release on `main` gets fixes.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's
[private vulnerability reporting](https://github.com/MarkTaylorTsai/phonecodex/security/advisories/new)
with steps to reproduce, the deployment mode (local, tailscale or cloudflare) and the version.
You should get a reply within a week.

## What is in scope

- Ways to reach the terminal or the toolbar API without the proxy password.
- Cross-site, DNS-rebinding or WebSocket tricks that drive a session from another web page.
- Leaks of the proxy password or its hash.

Running `ttyd` or the API directly on the internet, which the README tells you not to do, is out of scope.
