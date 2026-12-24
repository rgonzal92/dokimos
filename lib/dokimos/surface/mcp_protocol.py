"""MCP discovery and wire format shared with the isolated startup interpreter."""

from typing import Any, get_args

from dokimos import __version__
from dokimos.core.operations import MapMode, Operation

STRING = {"type": "string"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
OPERATIONS = get_args(Operation)
STEP = {
    "op": {"enum": OPERATIONS},
    "target": STRING | {"description": "URL or locator"},
    **{name: STRING.copy() for name in ("value", "scope", "save_as")},
}
STEPS = {
    "type": "array",
    "minItems": 1,
    "maxItems": 20,
    "items": {"type": "object", "properties": STEP, "required": ["op"]},
}
MAP_MODES = {"enum": get_args(MapMode)}


ASK = "Per user /dokimos:test or /dokimos:bug-hunt."
ASK_FIRST = ASK + " Record prerequisites."


_TYPES = {
    "steps": STEPS,
    "mode": MAP_MODES,
    **dict.fromkeys(("max_lines", "page", "top", "source", "max_nodes"), INT),
    "timeout": {"type": "number"},
    **dict.fromkeys(
        ("burst", "screenshot", "snapshot", "info_only", "reload_auth", "files", "details"), BOOL
    ),
}


def tool(name: str, description: str, fields: str, *required: str) -> dict[str, Any]:
    properties = {field: _TYPES.get(field, STRING) for field in fields.split()}
    needed = {"required": list(required)} if required else {}
    schema = {"type": "object", **needed, "properties": properties}
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    tool("browser_act", ASK_FIRST, "steps run_id burst screenshot snapshot snapshot_id scope find", "steps"),
    tool("browser_snapshot", ASK_FIRST, "scope cursor max_lines find info_only snapshot_id"),
    # The setup skill explains what reset closes and asks first.
    tool("browser_reset", ASK, "reload_auth"),
    tool(
        "map_query",
        ASK_FIRST,
        "mode target focus gaps setting criterion cite page top source files details reason after "
        "timeout max_nodes",
        "mode",
    ),
]


def error(code: int, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def content(text: str, failed: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": failed}


def response_for(request: Any) -> dict[str, Any] | None:
    """Return the response envelope. Only a valid tool call still needs dispatch."""
    response: dict[str, Any] = {"jsonrpc": "2.0", "id": None}
    method = request.get("method") if isinstance(request, dict) else None
    if not isinstance(method, str) or request.get("jsonrpc") != "2.0":
        return response | error(-32600, "Invalid request")
    if "id" not in request:
        return None  # Includes notifications/initialized.
    if type(request["id"]) not in (int, str):
        return response | error(-32600, "Invalid id")
    response["id"] = request["id"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return response | error(-32602, "Invalid params")
    if method == "initialize":
        response["result"] = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "dokimos", "version": __version__},
        }
    elif method == "ping":
        response["result"] = {}
    elif method == "tools/list":
        response["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        return response
    else:
        return response | error(-32601, "Method not found")
    return response
