# Holding a case and resuming safely

**Held cases.** Hold a case that needs approval as a whole, before its first
   step. Other cases share the page, so a half-filled form will be gone. If the
   need appears midway, stop before that action. Record a new decision with
   `authorized:false` and `resume`, the way back to the start of the case:

```json
{"kind":"decision","case":"C1","attempt":3,"rule":"Current","note":"Deleting needs approval","expected":"Order removed","source":"User this run","resume":{"path":"/orders","steps":[{"op":"click","target":"role:link:Open first"}]}}
```

   Give `path` as an address that opens directly. When it would contain a private
   record ID, use the list page with a step that opens the record by a safe label.
   Only without such a list use its pattern, such as `/orders/:id`, with
   `"needs_record":true`, and take the record from the plan or the user later.
   Name lasting targets in `steps`, never Refs. Leave typed values out and take
   them from the plan. Leave out any step that already saved or sent something.
   After approval the next Attempt must begin with `goto` to that same address,
   written from its first slash. Then
   repeat the setup steps on the live page.
