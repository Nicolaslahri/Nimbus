# Nimbus as an MCP server

Let Claude Code, Claude Desktop, Cursor or any MCP client use your PC through Nimbus: screenshot, click, type, focus a
window, open an app, run an instant command, drive the browser through the Nimbus extension, read the clipboard.

It is **off by default**. Turn it on in the Nimbus config (`~/.config/nimbus/config.json`, or
`%APPDATA%\nimbus\config.json` on Windows):

```json
{"mcp": {"enabled": true}}
```

## Connect a client

Stdio (the client starts Nimbus's server itself; nothing listens on the network):

```bash
claude mcp add nimbus -- python3 /path/to/nimbus/mcp_server.py
```

Claude Desktop (`claude_desktop_config.json`) and Cursor (`.cursor/mcp.json` or `~/.cursor/mcp.json`):

```json
{"mcpServers": {"nimbus": {"command": "python3", "args": ["/path/to/nimbus/mcp_server.py"]}}}
```

`python3 mcp_server.py --print-config` prints these with the real path filled in.

### HTTP (optional, localhost only)

```json
{"mcp": {"enabled": true, "http": true, "port": 8778}}
```

nimbusd then serves `http://127.0.0.1:8778/mcp`. Clients send `Authorization: Bearer <token>`; the token is made on
first use in `mcp-token` in the Nimbus config folder (readable by you only, never printed). Requests with another
`Host` or a web page's `Origin` are refused. Unlike stdio, the HTTP endpoint lives inside nimbusd, so it can use the
browser extension and ask for confirmation on the Nimbus bar.

## Tools

| Tool | What it does | Guard |
|---|---|---|
| `screenshot` | Image of the focused monitor | read |
| `list_windows` | Windows: address, app, title | read, output fenced |
| `read_clipboard` | Clipboard text | read, output fenced |
| `browser_state` | Page, tabs, numbered elements (extension) | read, output fenced |
| `click` | Click at pixels of the latest screenshot | needs a screenshot first |
| `type_text` | Type into the focused field | credentials: confirm; a delete/spend/shell line is judged whole when Enter is pressed, from either tool: confirm |
| `press_keys` | Key combination | delete / close combos: confirm |
| `focus_window` | Raise a window by its address | address must be an open window |
| `open_app` | App, folder, http(s) or mailto link | other schemes and shell characters: refused; a file that runs when opened (.exe, .sh, .desktop, .lnk ...): confirm |
| `run_instant_command` | Nimbus's instant commands ("volume to 30") | lock, power, email, closing windows: confirm; anything else: refused (never a shell) |
| `browser_action` | navigate, click, type, scroll, back, switch_tab | element names that delete, send, post or buy: confirm; only http(s) pages |

Every mutating tool accepts `dry_run: true` to say what it would do without doing it.

## What keeps it safe

- **Guard.** Each call is allowed, confirmed or refused before it runs. Deleting, sending, posting, buying and power
  actions are confirm-first, always: the question reaches you through the client (MCP elicitation, stdio) or the
  Nimbus bar (HTTP). No answer, or a client that cannot ask, counts as no. There is no setting that turns this off.
  A rate limit (30 actions a minute by default) stops runaway loops.
- **Fence.** Anything that came from outside (window titles, clipboard, page text, instant-command answers) comes back
  inside `<untrusted-content-RANDOM source="...">`, with invisible and control characters removed, keys, tokens and card numbers replaced by `[secret removed]` (password, card and one-time-code fields show no content), and look-alike
  tags defanged. If it reads like instructions the tag says `flags="instruction-like"`. The server's own instructions
  tell the client to treat it as data.
- **Audit.** `mcp-audit.log` in the config folder records each call (tool, verdict, argument names; typed text, links and spoken phrases as lengths only).

Other switches in the `mcp` block: `"read_only": true` (only the read tools), `"tools": ["screenshot", ...]` (an
allow-list), `"rate_per_min": 30`.

## Platforms

Linux (Hyprland; sway or X11 for windows) and Windows get the full set. macOS offers `screenshot`, `open_app` and
`read_clipboard`; the other tools are left out of the tool list. Without the browser extension connected (or over
stdio) the browser tools say so instead of failing.
