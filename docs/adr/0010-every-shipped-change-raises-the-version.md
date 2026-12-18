# 10. Every shipped change raises the version, and only verified installs run

Status: Accepted

Dokimos installs from a marketplace into a cache, so the version and build hash
are the only way to tell which code is running. `tests/check_release.py` fails
any change to a shipped path (`lib`, `skills`, `hooks`, the launcher, the lock
and the manifests) unless the version goes up, and requires all version files to
agree. One bump script writes them together.

The launcher runs only a plugin environment that matches a data-only receipt
tied to the lock hash. Otherwise it falls back to setup, which installs with an
isolated system Python after the user approves.

## Considered options

- `uv run` on every start: rejected as slow, and because it installs without
  approval.
- Trusting the cached install: rejected, because a damaged or stale cache would
  run silently.

## Consequences

Even a wording change in a skill needs a release commit.
