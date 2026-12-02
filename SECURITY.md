# Security policy

Stacks is an open-source desktop app that keeps everything on your own
machine.

## Reporting a vulnerability

Please report security issues **privately** through GitHub's private
vulnerability reporting: open the repository's **Security** tab and choose
**Report a vulnerability**. Don't open a public issue for a security
problem.

Include what you found, how to reproduce it, and what an attacker could do
with it. You'll get an acknowledgement, and a fix is coordinated with you
before anything is disclosed.

## In scope

- Anything that lets another program or website on the machine reach the
  app's local API, its data or the user's saved keys (the per-launch app
  token, CORS, the Office bridge).
- Code execution, SSRF or path traversal through uploads, course imports,
  the course browser or the assistant's tools.
- A tampered update being installed (updates are signed; see
  `docs/desktop-updates.md`).
- A secret committed to this repository.

## Out of scope

- Findings that need an already-compromised device or OS account (the
  desktop app trusts the user's own machine by design).
- Rate-limit or denial-of-service reports without a concrete impact.

## How the project handles secrets

No credential is ever committed. API keys live in the OS keychain. Every
commit is scanned (`scripts/scan_secrets.py`, plus gitleaks in CI).
