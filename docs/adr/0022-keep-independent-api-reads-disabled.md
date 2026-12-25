# 22. Keep independent API reads disabled

Status: Accepted

## Decision

An API expectation requiring `readback` records a Gap before dispatch.
Do not issue a request on either browser host, even with user approval.
Never repeat the save or substitute its HTTP status for independent proof.
Offline replay shows the same Gap without contacting the application.

## Evidence

Run `uv run --no-sync python -m pytest -qs tests/trial_readback.py`
with system Chromium. This optional trial uses a synthetic loopback service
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

## Conditions for reconsideration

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
