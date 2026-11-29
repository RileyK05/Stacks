# Security policy

Stacks is open source and runs in two editions: a desktop app that keeps
everything on your own machine, and a hosted web app. Both are built from
this repository.

## Reporting a vulnerability

Please report security issues **privately** through GitHub's private
vulnerability reporting: open the repository's **Security** tab and choose
**Report a vulnerability**. Don't open a public issue for a security
problem.

Include what you found, how to reproduce it, and what an attacker could do
with it. You'll get an acknowledgement, and a fix is coordinated with you
before anything is disclosed.

## In scope

- Anything that lets one account read or change another account's data
  (courses, sources, chats, study records, keys).
- Authentication, session or token flaws.
- Ways to spend platform model credits or storage beyond an account's
  limits.
- Code execution, SSRF or path traversal through uploads, sync or the
  assistant's tools.
- A secret committed to this repository.

## Out of scope

- Findings that need an already-compromised device or OS account (the
  desktop app trusts the user's own machine by design).
- Rate-limit or denial-of-service reports without a concrete impact.
- Self-hosted deployments configured against the documented defaults.

## How the project handles secrets

No credential is ever committed. API keys live in the OS keychain on
desktop and in environment configuration on the server, and production
refuses to start with a missing or default secret. Every commit is scanned
(`scripts/scan_secrets.py`, plus gitleaks in CI). The full set of security
rules is in `docs/plan-dual-edition.md`.
