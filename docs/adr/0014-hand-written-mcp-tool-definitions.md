# 14. Keep MCP tool definitions and capabilities hand-written

Status: Accepted

`dokimos mcp` offers four tools. Their schemas are written by hand to stay
within the tool-definition budgets. The capabilities text in the build line is a
hand-picked list of features, not a copy of the schemas, and the session start
check compares it with the expected build.

## Considered options

- A registry that holds each tool's schema, argument hints and handler and
  generates the capabilities text: rejected. Four tools rarely change, so the
  registry is structure kept for tools nobody has planned, and generated
  capabilities text would change what the start check reads.
- Hand-written definitions whose hint lists come from the existing schema
  constants, with a test that every listed capability exists in the tools:
  chosen.

## Consequences

Adding a tool still means editing the schema list, the argument types and the
call handling. Reopen this decision if tools start to be added often.

The Page dossier uses the existing `map_query` context mode and `details`
flag. The build still advertises `map=query`. The planning guide documents
the combination without adding another tool or schema field.

## TypeScript discovery (0.2.2)

Use the same four hand-written definitions with a combined limit of
1,890 UTF-8 bytes. Discovery, ping and the pre-setup Info-only Check
use Node built-ins. Once setup is verified, validate the call envelope
with the MCP SDK and the arguments with the tool's own schema. Return
only field names from the schema when describing validation errors.
Pass the Source Map lookup to the server at startup.
