# Trace an issue through the shipped source

Find the code that produced each symptom, then test that explanation against
the session's evidence. Search only the plugin folders named in
/dokimos:debrief.

## Match the source to the session

Read `version` in `${CLAUDE_PLUGIN_ROOT}/.claude-plugin/plugin.json`. Compare
it with each `Dokimos <version> build=<hash>` line the session printed, then
fill in the template's Source line:

- Reading cannot compute the build hash. Equal versions alone leave the build
  unchecked, so say that.
- `installed=match` in an Info-only Check shows that the installed files
  matched the running build at that moment. Cite it if the plugin was not
  updated or reloaded later. `installed=changed` means they differed.
- If the versions differ, no version was printed or the plugin changed during
  the session, name the issues whose evidence may come from other source.
  Label their causes Likely at best.

## Follow each issue

1. List the facts in order: every call, exact message, recorded error code and
   later refusal. Mark missing facts unknown. An agent's summary of a message
   is not its exact text.
2. Search for the longest fixed part of the message. Dynamic values split it,
   so try shorter parts. If nothing matches, say so. The text may come from
   the browser, Claude Code or the application.
3. Read the whole function that produced it, then its callers up to the tool
   or command the agent used. A message built at a catch-all hides its cause,
   so list every path into it.
4. Walk the ordered calls through each condition on that path. Mark every fact
   as explained, contradicted or unexplained.
5. Test the obvious explanation against at least one rival. Name the fact that
   rules each one out. If no fact separates them, keep both.
6. Search the skills and tool descriptions for a rule behind the agent's
   action. If a guide told the agent to do it, cite the guide as part of the
   cause.
7. Trace the full chain from the state mutator through the error site and into
   post-error capture and rendering. Check sibling lookup paths that share or
   duplicate the rule. Read `docs/adr/` and `GLOSSARY.md` before proposing
   changes. Record conflicts and required amendments under **ADR check**.
   Follow the aftermath. Note when the refusal also locks a record, ends an
   Attempt or forces a restart, and cite the code that does it.
8. Search for other callers of the faulty code. Look for one shared cause
   behind several symptoms and report those as one issue with each symptom.

An issue is traced when every fact from step 1 is marked and every path from
step 3 is ruled out or kept.

## Label causes

An incident can have **multiple contributing factors** (for example, an
application-specific workflow interacting with a strict skill rule or a timing
limit). List every supported factor rather than forcing one root cause.

- **Traced in source**: the code path explains every observed fact and no
  rival survives.
- **Likely**: the source allows it. Name the missing fact that would settle
  it. Use this when the cause depends on code outside the plugin folders, such
  as the browser library.
- **Unknown**: evidence is missing, truncated or conflicting. List what you
  checked and name the missing evidence needed to settle it.
- **Application-specific**: the behavior stems from one application's layout,
  roles, frames, settings or workflow rather than a general Dokimos defect.
- **Intended behavior**: the source or a guide requires it on purpose. Cite
  the rule and say what confused or blocked the agent.

You did not replay the issue. Say "traced" and never call it reproduced.

## Recommend the smallest justified response

Match the recommendation to **severity and evidence**. Choose the smallest
option below that solves the issue:

1. **Make no change**: use this when the cause is Unknown, the evidence is
   incomplete, the event looks isolated or existing tools already cover it.
   Name the missing evidence needed before acting. Never recommend a permanent
   core rule or global prompt rule from an incomplete incident.
2. **Keep local**: store an application-specific fact, workflow note or
   setting in the project's local Workspace rather than in Dokimos core code
   or global skills.
3. **Relax restriction**: remove or narrow a Dokimos limit or instruction that
   blocked safe work without protecting permissions or evidence integrity.
4. **Fix Dokimos defect**: source trace and evidence confirm a Dokimos bug. A
   single serious defect (such as a safety breach, data corruption, crash or a
   false pass without decisive Case Evidence) justifies an immediate fix
   recommendation and regression test.
5. **Propose reusable capability**: existing tools cannot express a general QA
   need cleanly and the capability applies beyond one application.

Before recommending any core code or global skill change (options 3, 4 or 5),
complete the **Portability** check: explain why the change also makes sense
for an unfamiliar application. If it only helps one application, choose
**Keep local** or **Make no change**.

## Give the builder the evidence

Write "unknown" for each item you cannot establish:

- the redacted steps in order, with op names and which step failed
- each target as a ref, selector or saved name, without its text
- whether the call sent a `scope`, `find` or `cursor`
- the kind of control, native or custom
- the Attempt number and `decision.rule`
- the error code in the Run Report, which can differ from the chat message
- `steps_completed` against the number of steps sent

## Quote the source

- Write paths from the plugin root, such as `src/core/build.ts:25` or
  `:31-40`. The full install path is private.
- Copy whole lines exactly, each on its own line, with its line number in front
  if useful. Quote the function declaration to name a function. `debrief-check` accepts
  exact lines and may flag shortened or changed ones.
- Quote at most five lines per issue: the condition, the message and the link
  between them.
