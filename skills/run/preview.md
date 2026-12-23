# Risk preview

Use the actual launcher paths and one shell-quoted redacted JSON object
under 64 KiB. Escape apostrophes as `\u0027`. Omit private values.

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" report preview --record '<JSON>'`

```json
{"kind":"plan","mode":"regression","cases":[{"id":"C1","page":"web:/items","risk":"lost filter","conditions":"Viewer","checkpoint":"return","priority":"P1","source":"current R1","basis":"rule"}]}
```

- Use `regression`, `smoke` or `bug-hunt`. Set `basis` to `rule`, `symptom`
  or `unknown`. Cite the specific evidence in `source`. For a stated goal
  include `goal` (CHECK BEHAVIOR, REPRODUCE or VERIFY FIX). For a confirmed
  correction include `deployment_fix` and `deployment` as in
  `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md`.
- Set `"required":true` for a requested check or criterion and `outside` to
  `unit`, `API` or `manual` only for an Outside-Browser Check. Add `assertion`
  for a reviewed test with its actual `page`, `risk`, `conditions`, `checkpoint`,
  `file` as repo:path, `declaration` as the test start line and the saved
  16-digit hex digest without @ in `revision`. Use a verified repo:route
  for page. Set `line` to the assertion line and `check` to the exact safe
  expect matcher call without await or semicolon. Cite a split call at its first
  line and join its lines. For an inspected navigation-only test use line 0 and
  omit check. A preview opens at most 20 cited files and counts the citations
  left unchecked. Omit sensitive or unverified claims. Review semantics yourself. A matching line proves only source identity.
  Never lower priority on a partial, unrelated, missing or unverified assertion.
- For expansion set top-level `progress` to initial IDs and cited decisions
  resolved, e.g. `{"C1":"consumer verified at web:List.ts:12"}`. Give each
  additional risk or Page its specific `expand` reason. Set `stop` when
  `equivalent`, `unrelated`, `limit` or `safety` applies.
- The fenced preview lists ID, Intent, assertion coverage and disposition.
  It writes nothing and grants no authority. Keep selected and expanded
  rows, including blockers, and preserve all Gaps. On error keep unresolved
  work visible and skip expansion. Carry the reasons into the plan or
  first decision note. Put unresolved scope in `start.gaps`.
