"""A tiny MCP server over stdio for tests: tools echo, list_notes (read-only hint), delete_note, plus a noisy log line."""
import json
import sys

TOOLS = [
    {"name": "echo", "description": "Echo some text back", "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "what to say"}}, "required": ["text"]}},
    {"name": "list_notes", "description": "List the user's notes", "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True}},
    {"name": "delete_note", "description": "Delete a note by id", "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
]


def reply(i, result=None, error=None):
    m = {"jsonrpc": "2.0", "id": i}
    m["error" if error else "result"] = error or result
    sys.stdout.write(json.dumps(m) + "\n")
    sys.stdout.flush()


print("starting up (not json)", flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    method, i = msg.get("method"), msg.get("id")
    if method == "initialize":
        reply(i, {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "0"}})
    elif method == "tools/list":
        if msg.get("params", {}).get("cursor"):
            reply(i, {"tools": TOOLS[2:]})
        else:
            reply(i, {"tools": TOOLS[:2], "nextCursor": "p2"})
    elif method == "tools/call":
        p = msg["params"]
        if p["name"] == "echo":
            reply(i, {"content": [{"type": "text", "text": "echo: " + p["arguments"]["text"]}]})
        elif p["name"] == "list_notes":
            reply(i, {"content": [], "structuredContent": {"notes": ["a", "b"]}})
        else:
            reply(i, {"isError": True, "content": [{"type": "text", "text": "no such note"}]})
    elif i is not None:
        reply(i, error={"code": -32601, "message": "nope"})
