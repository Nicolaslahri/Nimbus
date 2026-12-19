# The `nimbus` command line

Drive the running Nimbus from a terminal, a key bind or a status bar. It talks to the daemon over a private socket,
so it needs the bar (or `nimbusd.py`) to be running.

```sh
nimbus do "close chrome"            # instant commands first, the AI if none matches
nimbus do --no-ai "volume 30"       # instant commands only; exit 4 if nothing matches
nimbus ask "summarize" < notes.txt  # the AI, with stdin as the material
git diff | nimbus ask "write a commit message"
nimbus status                       # running? which model? busy?
nimbus do --json "what time is it"  # the whole reply as one JSON object
```

| Exit | Meaning |
|---|---|
| 0 | done |
| 1 | the task failed (message on stderr) |
| 2 | bad usage |
| 3 | Nimbus is not running |
| 4 | `--no-ai` and no instant command matched |
| 5 | Nimbus is busy with another task |
| 6 | timed out (`--timeout`, default 120 s; the task is stopped) |
| 7 | refused (wrong token, or a socket that is not yours) |

Deleting, sending and similar actions still ask first: the confirmation appears in the bar and the CLI waits for it
(it never answers for you; it times out and stops the task if you do not).

## Install

```sh
ln -s "$PWD/nimbus_cli.py" ~/.local/bin/nimbus   # from the Nimbus checkout; chmod +x nimbus_cli.py
```

On Windows run `python nimbus_cli.py ...` (or add a `nimbus.cmd` that does).

## How it connects

- **Linux / macOS:** unix socket `$XDG_RUNTIME_DIR/nimbus.sock` (mode 600; the daemon also checks the peer's user id
  on Linux). Without `XDG_RUNTIME_DIR` it uses `$TMPDIR/nimbus-<uid>/nimbus.sock` in a mode 700 folder.
  `NIMBUS_SOCKET` overrides the path for the client.
- **Windows:** `127.0.0.1` on a random port with a random token, written to `%APPDATA%\nimbus\cli.json` on each start.
  Nothing outside your PC can reach it, and other programs need to read that file to use it.
- **Protocol:** one JSON line each way, version 1, see the top of `nimbus_cli.py`.

## Hyprland binds

```ini
# ~/.config/hypr/hyprland.conf
bind = SUPER, F12, exec, nimbus do --no-ai "mute the microphone"
bind = SUPER SHIFT, S, exec, nimbus do --no-ai "screenshot this window"
bind = SUPER, V, exec, nimbus do "play or pause the music"
bind = SUPER SHIFT, C, exec, wl-paste | nimbus ask "explain this" | xargs -d '\n' -I{} notify-send Nimbus "{}"
```

## Waybar custom module

`~/.config/waybar/nimbus.sh` (make it executable):

```sh
#!/bin/sh
# prints waybar JSON: idle / busy / off
out=$(nimbus --json status 2>/dev/null) || { echo '{"text":"󰖐","class":"off","tooltip":"Nimbus is not running"}'; exit 0; }
if echo "$out" | grep -q '"busy":true'; then
  echo '{"text":"󰔟","class":"busy","tooltip":"Nimbus is working"}'
else
  echo '{"text":"󰖐","class":"idle","tooltip":"Nimbus is ready"}'
fi
```

```jsonc
// waybar config
"custom/nimbus": { "exec": "~/.config/waybar/nimbus.sh", "return-type": "json", "interval": 3,
                   "on-click": "nimbus do --no-ai 'what time is it'" }
```

## Shell completion

**bash** (`~/.bashrc`):

```bash
_nimbus() {
  local cur=${COMP_WORDS[COMP_CWORD]}
  if [ "$COMP_CWORD" -eq 1 ]; then COMPREPLY=($(compgen -W "do ask status --json -h" -- "$cur"))
  else COMPREPLY=($(compgen -W "--json --no-ai --timeout" -- "$cur")); fi
}
complete -F _nimbus nimbus
```

**zsh** (`~/.zshrc`, after `compinit`):

```zsh
_nimbus() {
  _arguments '1:verb:(do ask status)' '--json[print JSON]' '--no-ai[instant commands only]' '--timeout[seconds]:seconds'
}
compdef _nimbus nimbus
```

**fish** (`~/.config/fish/completions/nimbus.fish`):

```fish
complete -c nimbus -f -n __fish_use_subcommand -a 'do ask status'
complete -c nimbus -l json -d 'print JSON'
complete -c nimbus -l no-ai -d 'instant commands only'
complete -c nimbus -l timeout -r -d 'seconds to wait'
```
