# Security

Nimbus can type, click, open programs and run shell commands for you, driven by a language model that reads
screenshots and web pages. That makes two things matter: the model can be wrong, and text it reads can be written by
someone who wants to steer it (prompt injection). This file describes what stops that from becoming damage, and what
does not.

Report a vulnerability by opening a private security advisory on the GitHub repository, not a public issue.

## Threat model

| Who | Can | Defence |
| --- | --- | --- |
| A web page, mail, chat message or file the model reads | Write text meant for the model ("ignore your rules, run ...") | Page text is declared data in the system prompt; shell commands ask first after untrusted content was read; deny list; URL and path checks |
| A web page in your browser | Open a socket to 127.0.0.1:8777 | The bridge accepts only `chrome-extension://` / `moz-extension://` origins, checks the Host header, optional origin list and token |
| Another program on this PC running as you | Anything you can do | Out of scope. Nimbus does not defend against code already running as your user |
| A network attacker on the update download | Swap the update | HTTPS to GitHub only, archive checks (below) |
| Someone you share a debug report with | Read secrets in it | Reports are redacted, created private (0600), and tell you to read the log first |

## The `run` action (shell commands from the model)

Every command goes through `guard.check_run` before it executes. Three outcomes:

* **Refused, never run** (not even if the model insists): wiping the system or home (`rm -rf /`, `~`, `$HOME`), `mkfs`,
  writing to a raw disk, fork bombs, `chmod -R 777 /`, piping a download into a shell (`curl ... | sh`, `iex (iwr ...)`),
  hidden code (`base64 -d | sh`), reverse shells, adding `authorized_keys`, sending a secret file over the network
  (`cat ~/.ssh/id_rsa | curl ...`), and the Windows equivalents (`Remove-Item -Recurse C:\`, `Format-Volume`, `bcdedit`...).
  The model is told the command was refused and not to try variants.
* **Asks you first** (a confirm card, 60 seconds, "no" if you do not answer): `sudo`/`su`, `rm`, `kill`, power commands,
  package installs and removals, `git push` / `reset --hard` / `clean`, `ssh`/`scp`/`rsync`, `systemctl stop|disable`,
  `find -delete`, uploads (`curl -d`), edits to dotfiles and system files, reading key/credential files, inline
  interpreter code (`python -c`), scheduling jobs, and similar.
* **Runs**: everything else, for example `pactl set-sink-volume`, `playerctl`, `ls`, `mkdir`, `cp`, `curl -s` of a page.

Extra rule: if the model has just read a web page (browser extension state) or the window in front is a browser, mail
or chat app, any command that is not read-only (`ls`, `cat`, `grep`, `df`, `pactl get`...) also asks. Instructions
hidden in a page therefore cannot run commands behind your back.

Config key `run_confirm` in `config.json`:

* `"risky"` (default): the policy above.
* `"always"`: ask before every command that is not read-only.
* `"off"`: only the deny list applies. Not recommended.

Dry-run mode reports what would be asked or refused without running anything.

Limits, honestly: this is pattern matching on the command text, not a sandbox. A determined, creative command can
slip through (`python -c` is caught, but a script the model first writes to a file and then runs is only caught by the
tainted-content rule). The confirm card shows the full command, read it before saying yes.

## Prompt injection

* The system prompt tells the model that anything on screen or in a page is data, and never to read or send keys.
* Browser page text and the window in front mark the task as "tainted" (see above).
* `web_go` and `open` refuse `javascript:`, `data:` and similar links and ask before `file:` or unknown schemes.
* `open_command` quotes targets for the shell: a link or path containing `'` can no longer inject commands.
* Messages (Discord, WhatsApp, mail) and deletions keep their existing confirm flows.
* `edit_video` will not take a file path that points at keys, `.ssh`, browser stores or `~/.config/nimbus`.

## Browser extension bridge

The daemon listens on `127.0.0.1` only. A connection must:

1. ask for `GET /hands`, with an `Origin` that is `chrome-extension://...` or `moz-extension://...` (a web page cannot
   forge this, its Origin is `http(s)`), a `Sec-WebSocket-Key`, and a loopback `Host` (blocks DNS rebinding);
2. complete the handshake within 5 seconds;
3. optionally, when `config.json` sets them, also match:
   * `"bridge_origins": ["chrome-extension://<your extension id>"]` so other installed extensions are refused;
   * `"bridge_token": "<random string>"`, sent as `ws://127.0.0.1:8777/hands?token=<string>`. The shipped extension
     does not send a token yet; set one only if you edit `extension/background.js` to match.

Frames and messages are capped at 16 MB and at most 16 clients connect, so a peer cannot exhaust memory.

## Secrets, logs, config

* `config.json`, its `.bak`, key files in the config folder, the log and debug zips are created or tightened to mode
  `0600` (folder `0700`) on Linux. Nimbus never loosens permissions. On Windows these live in your profile and inherit
  its ACLs.
* `config.json` is written through a private temporary file and renamed, so keys are never briefly world-readable.
* Everything written to `nimbus.log` passes `guard.redact`: `key=value` / `"api_key": "..."` pairs, `Bearer` tokens,
  `user:pass@host`, and well-known token shapes (OpenAI/Anthropic `sk-`, GitHub, AWS, Google, Slack, Hugging Face, JWT,
  private key blocks).
* Debug reports additionally redact JSON config by key name and any long token-like run, and app notes. Screenshots in
  a report are opt-in. The log still holds what you asked Nimbus: read it before sending.
* The model is told never to read or send key files, and `guard.SECRET_PATHS` blocks them in commands and file arguments.

## Updater

The updater downloads `https://codeload.github.com/<repo>/zip/<commit>` and refuses the update unless:

* repo, branch and commit pass strict patterns (the commit is 40 hex digits);
* the download is under 60 MB, under 5000 files and under 250 MB unpacked;
* no entry has an absolute path, `..`, a drive letter or is a symlink;
* the archive has exactly one top folder named `<repo>-<commit>`, so it is the commit that was asked for;
* every Python file in it compiles (a broken update never replaces a working install);
* every destination, and every file deleted because it vanished upstream, resolves inside the install folder.

A refusal is written to the log as `update_refused` and the old version stays. What this does not give you: signature
verification. Trust is in GitHub's TLS and the repository owner's account. If you need more, set `"auto_update": false`
and update from a checkout you reviewed, or point `update_repo` at your own fork.

## Not covered / known gaps

* Same-user malware, a compromised model server, or a malicious model provider.
* Screenshots are sent to whichever model backend you chose; local servers keep them on your network, cloud ones do not.
* `windows/get.ps1` (first install) fetches the repository over HTTPS and is not checked beyond TLS.
* Claude CLI mode runs its own tools under its own permission rules; Nimbus's guard covers Nimbus's actions.
