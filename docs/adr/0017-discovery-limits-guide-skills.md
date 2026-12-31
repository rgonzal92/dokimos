# 17. Report discovery costs while keeping follow-up lookups available

Status: Accepted

A shared dependency can lead to more Pages than fit in one result. Return
bounded evidence with a continuation when available. Keep the saved
Generation stable across pages. Report omissions and let the agent follow
leads that matter to the requested test.

The `[map]` discovery settings guide investigation. The Context Packet
reports changed settings. A `map_query` with a `plan_id` meters calls,
evidence bytes and elapsed time on this connection. Beyond the configured
lookup count, 30,000 bytes or 60 seconds, show a notice and return the
result. Each lookup retains its own deadline and size limits.

This meter cannot account for other connections, command-line queries
or direct source reads. Treat it as a partial cost estimate.
