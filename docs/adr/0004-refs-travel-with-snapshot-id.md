# 4. Refs travel with their snapshot ID

Status: Accepted

## Decision

A snapshot prints its ID once and lists each control with a short ref such as
`e24`. A browser call that uses short refs names that snapshot ID once. A ref
written with its ID, such as `s123:e24`, still works on its own.

Playwright numbers refs per document. Replacing a document or removing a frame
invalidates the Snapshot. History updates such as `pushState` and `replaceState`
keep the document and its Refs.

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
