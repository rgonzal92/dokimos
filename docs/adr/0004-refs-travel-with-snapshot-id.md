# 4. Refs travel with their snapshot ID

Status: Accepted

## Decision

A snapshot prints its ID once and lists each control with a short ref such as
`e24`. A browser call that uses short refs names that snapshot ID once. A ref
written with its ID, such as `s123:e24`, still works on its own.

Playwright numbers refs per document. Replacing a document or removing a frame
invalidates the Snapshot. History updates such as `pushState` and `replaceState`
keep the document. See the amendment on Page addresses for its Refs.

A bare `e24` copied from an earlier page could act on a different control
without any error. Naming the ID keeps the "Stale reference" protection and
removes the ID that used to repeat on every row, 26–33% of snapshot text.

## Considered options

- Bare refs that always mean the latest snapshot: rejected, because they can hit
  the wrong control after navigation.
- A shorter ID on every row: keeps about two thirds of the repeated text.

## Amendment on moving records (2026-12-22)

A page can keep a field in place while showing another record in it.
An entry is a fill, a native selection, a key other than Escape or a script
given one element. Until a fresh Snapshot, require a unique role and name
outside rows, list items and repeated cards. Remember the surrounding
heading and card across calls. Navigation alone cannot establish which
record is now on screen.

Refuse a predictable conflict before the first step. Wait for the previous
entry to settle and the field to become editable before checking it again.
If a record changes during the batch, stop and preserve the completed
steps and lock under ADR 0016. Tab can save the old field, so it gets the
same record checks. A targeted key on a different field requires fresh
evidence. Distinct form fields and a unique Submit can share a batch.

A picker can take focus and save a blank value during a second page read.
For a later fill, check the field across its focus handlers and enter the
value in one browser turn. Chromium's insertText editing command preserves
native input and change handling, but does not supply the normal
beforeinput event. Use a separate ordinary fill from a fresh Snapshot
where Chrome reports an existing input validator. Honor cancellation by
validators attached during focus. If the editing command is unavailable,
stop without retrying. Recheck these assumptions when upgrading Chrome.

## Amendment on single use and Page addresses (0.2.15)

A `snapshot_id` also authorizes one page-changing call. Dokimos issues it, so
a resent call always names a spent ID, while an agent could invent a new key
for the same action. The first ID comes from the reset, before any page is
open. Checks and waits leave an ID usable. A refusal before the first step
spends nothing. Any page-changing call retires every ID issued before it, and
so does a new client of a Shared Browser.

A single-page application can show another record in the same button after a
history update. Refs now go stale when the path or hash route changes. Framed
Refs also depend on the paths of child frames. A changed query string keeps
them, because filters and tabs often use it.

Marking every Ref stale after any change was rejected. Typing changes the page
too, so a form would need one call per field. The existing identity check
already refuses a Ref when its own control or row changes.

After an entry, a later click or hover may name a control that is not shown yet.
Dokimos waits for it when its turn comes and applies the same record rules. It
still refuses a known conflict, or an entry into a control not yet shown,
before the first step.

## Amendment on partial replies (0.2.22)

Keep full bounded Snapshots as the default. A test host can select compact
replies for actions that omit `snapshot`. This changes no tool parameters.
Explicit true still requests a full view and false still suppresses routine
output. Safety and recovery reads apply in either case.

A partial reply uses the same fresh, validated view as a full reply. It can
issue Refs only for controls it prints. Its Cursor lets the caller read
the whole captured view from the beginning without another action. Keep
one view per tab. When a failure or dialog is reported after capture, use
the ordinary view and withdraw any unprinted Refs.

Changing calls still spend earlier IDs. A form filled one field at a time
can therefore require several additional Cursor calls. Prefer a permitted
batch or verified Intent Locators. Never carry an old Ref forward. Measure
complete conversations, including recovery and rediscovery, before
changing the default. Reply bytes alone cannot establish a token saving.

## Repeated keys on a native field

A native key can change the accessible text that identifies its own Ref.
Accept that change only for the same field when the browser reports a
trusted input event and the resulting value still matches. Keep the focus,
form, record, Frame Chain and Page checks. A script replacing the value
cannot renew the Ref. Keep the value out of Snapshots and Run Reports.
