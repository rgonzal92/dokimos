# Manual start fields

Ask once per decision across case IDs. Avoid duplicate questions and gaps.
   Give the smallest permitted follow-up in actions for every distinct open decision.
   Use strings, e.g. `"exclusions":["/summary — outside the user’s explicit list-filter check"]`.
   For each `exclusions` entry name the candidate, cite the source and explain
   why it falls outside scope. Exclusions grant no coverage. The report lists
   selected case IDs per criterion and Page. Keep every unselected case intact.

Preserve all plan and packet gaps in `gaps`. At start mark informational items by
   their 1-based gap ID. Example for unknown automated coverage, unrelated map
   warnings and a shared header on another page, in that order:
   `"advisories":{"g1":"automation","g2":"mapping","g3":"lead"}`.
   Use only the applicable keys. Keep these visible in the final report.

Opening gaps g1, g2 and questions q1, q2 use their original 1-based positions.
   Bind each open, directly observable fact to its verifying case at start in
   `"observations":{"g1":"C1"}` or one required rule in `"requirements":{"q1":"C2"}`.
   Never bind a requirement or mixed item as an observation. Untyped entries
   need explicit user answers. Keep normal session observations in notes.
   Use only documented keys for `start` and its cases. Omit `note` and
   `plan`. Every entry in a case's `criteria` or `pages` list must match a
   string in the corresponding top-level list exactly. Use unique entries
   and exact case IDs in `selected`. Put the plan ID, build, approval and other context in the first decision note.

Carry each Case Intent into `cases[].intent`. Include unresolved goals
   and rules by ID in `questions`. In the Test Plan example the user gave
   both for Submit, only a goal for Delete and neither for Cancel.

```json
{"kind":"start","command":"test","ticket":"ABC-1","criteria":["Submit visible"],"pages":["/items"],"cases":[{"id":"C1","intent":"CHECK BEHAVIOR","criteria":["Submit visible"],"pages":["/items"],"prerequisites":["Viewer"],"transition":false},{"id":"C2","intent":"REPRODUCE","criteria":[],"pages":["/items"],"prerequisites":["Viewer"]},{"id":"C3","intent":"UNCONFIRMED","criteria":[],"pages":["/items"],"prerequisites":["Viewer"]}],"selected":["C1","C2","C3"],"gaps":[],"exclusions":[],"questions":["Should Viewers see Delete in C2?","What is the goal for C3?","What should Cancel do in C3?"],"actions":[]}
```
