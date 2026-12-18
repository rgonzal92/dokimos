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
