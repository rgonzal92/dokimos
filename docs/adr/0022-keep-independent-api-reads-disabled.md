# 22. Keep independent reads out of passive browser checks

Status: Accepted

## Decision

A browser API expectation requiring `readback` records a Gap without
dispatching a request. Neither browser host may repeat the save or treat
an HTTP status as proof of persistence. Offline replay contacts no service.

The separate CLI `readback` command supports GET and HEAD on approved
application destinations. It rejects sign-in paths and redirects, limits
time and bytes, and can check an expected context. It returns bounded,
redacted output. This separate client does not inherit the signed-in
browser session. Its response alone cannot establish that a particular
browser action persisted a value.

## Evidence

The original trial used a synthetic loopback service
and a browser session in an isolated world. The service counts requests.

In six trials with Chromium 159, a normal fetch sent one GET. Closing a
reused connection before its response made one fetch send two GETs and
still report success. The server also switched accounts while the page
still showed the approved account. The reader detected the change only
after sending the request. Isolation of scripts cannot prevent either
failure.

The trial refused a redirect without following it. A 4 KiB limit plus one
overflow byte caught a compressed response expanding to 1 MiB. This limits
the bytes taken by the reader, without proving a bound on browser buffering.

## Conditions for reconsidering browser readback

- Prove one request at most, with no retries or redirect follow-up. Bind
  separate, unexpired approval to the active session, account, record,
  save and revision before sending. Refuse on uncertainty or cancellation.
- Use only reviewed, named, read-only templates on the application origin.
  Keep credentials inside the session. Enforce the decoded size bound
  before buffering. Return only bounded, redacted evidence.
- Check the returned record, value and freshness against the original save
  at a documented verification point. A stale or delayed result leaves a
  Gap. Application evidence alone cannot prove database durability.
- Repeat the safety and privacy checks on both hosts before enabling reads.

## Amendment — opt-in CLI readback command (0.2.47)

Browser hosts (`browser_act` / passive API expectations) continue to forbid
automatic independent `readback` requests per the decision above. Separately,
a user-confirmed CLI subcommand (`dokimos readback <url> [--method GET|HEAD] [--expect <context>]`,
excluded from Guard Tier 3 auto-allow per ADR-0008) provides a bounded,
read-only verification read outside the browser host. It enforces `GET`/`HEAD`
only, approved non-auth application hosts, `redirect: "error"`, zero automatic
retries, streaming decoded-byte abort at 64 KiB before buffering unbounded
bodies, optional expected account/scope context matching, and `evidenceText`
secret masking. Passive browser API status checks still never establish save
persistence on their own (ADR-0016, ADR-0020).
