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
* **Asks you first** (a confirm card, 60 seconds, "no" if you do not answer), and only for deletes (policy in
  `safety/ask.py`, one decision point behind `Task.confirm`): `rm`/`rmdir`/`del`/`Remove-Item` of your files and folders
  (even when they would go to the trash), emptying the trash, `find -delete`, `dd` to a device, `mkfs`, `diskpart`,
  `git push --force`, `git branch -D`, `gh repo delete`, package removals and uninstalls, `DROP DATABASE`. Asked once per
  task; an allow is remembered for that task. Scratch files under temp and cache folders are not asked about.
* **Runs**: everything else, for example `pactl set-sink-volume`, `playerctl`, `hyprctl`, `mkdir`, `cp`, `curl -s` of a
  page, installs, `sudo` (the system asks for the password itself), `pkill`. Each one that used to ask is logged as
  `auto_ok` in the activity log.

Extra rule: if the model has just read a web page (browser extension state) or the window in front is a browser, mail
or chat app, a command that deletes (see above) asks even where a plain one would be allowed. This check only escalates
deletes: it adds no question to anything else. The refuse list still applies. Instructions hidden in a page therefore
cannot delete things behind your back.

Config key `run_confirm` in `config.json`:

* `"risky"` (default): the policy above.
* `"always"`: ask before every command that is not read-only (only honoured when settings "Ask before" is "More").
* `"off"`: only the deny list applies. Not recommended.


Limits, honestly: this is pattern matching on the command text, not a sandbox. A determined, creative command can
slip through (`python -c` is caught, but a script the model first writes to a file and then runs is only caught by the
tainted-content rule). The confirm card shows the full command, read it before saying yes.

## Prompt injection

* The system prompt tells the model that anything on screen or in a page is data, and never to read or send keys.
* Browser page text and the window in front mark the task as "tainted" (see above).
* `web_go` and `open` refuse `javascript:`, `data:` and similar links and ask before `file:` or unknown schemes.
* `open_command` quotes targets for the shell: a link or path containing `'` can no longer inject commands.
* Messages (Discord, WhatsApp, mail) keep their short review pause (a countdown with Cancel, not a question); deletions
  ask once per task. The setting "Ask before" (`ask_before` in `config.json`) is "deletes" by default and "more" brings
  back every older card (payments Nimbus makes, unnamed recipients, public posts, force-pushes, installs, writes outside
  your folders).
* `edit_video` will not take a file path that points at keys, `.ssh`, browser stores or `~/.config/nimbus`.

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

## Wallet, ordering and browser bridge pairing

Since the wallet and ordering features Nimbus can also hold your passwords and cards and buy things. This part says what is protected, how, and what is not. It supersedes the older note that the bridge takes only an optional token: the pairing code below is now required.

### The rules that never bend

1. The AI model never sees a secret. It sees opaque handles (`login:amazon`, `card:hdfc`, `addr:home`) and masked hints
   ("Visa ending 4242"). There is no model tool that returns a secret, and no model tool that presses Pay.
2. A secret goes from the wallet service to the web page and nowhere else. It is written into the field by the browser
   extension, for the real origin of the frame, after a one-time authorization.
3. A purchase needs a yes from you, on this computer, for the exact total shown. A phone, the MCP server or any remote
   client cannot give it (unless you turned on `remote_pay_yes`, which is off by default; even then the extra confirmations for a purchase over
   your per-order limit, a first order from a shop, or a shop off your allow-list still need this computer).
4. You do the OTP, 3-D Secure, UPI approval and CAPTCHA yourself. Nimbus does not read them and does not try to
   get around them.
5. If anything differs between what you confirmed and what the page shows when Pay would be pressed, nothing is bought.

### What protects what

| Layer | File | What it does |
| --- | --- | --- |
| Wallet service | `wallet/service.py` | Holds the vault. JSON-RPC on a unix socket (a named pipe on Windows; that transport has not been run on Windows yet and needs a Windows run before you rely on it) with a separate token per role: `host`, `daemon`, `ui`. The daemon role can list masked hints and ask for a fill authorization; it cannot read a secret, change items, or unlock. Only `ui` can unlock, add or delete. Only `host` (the native messaging host) can release a fill value, and only against a one-time nonce. |
| Origin check | `wallet/origin.py`, `extension/wallet/origin.js` | A fill is released only if the frame's real origin (public-suffix aware, punycode and look-alike checked) is bound to that item. A different or look-alike origin gets nothing. |
| Extension broker | `extension/wallet/broker.js` | Chooses the field itself, checks the tab holds a navigation ticket for the origin, checks the frame, writes the value, wipes it. Masks values in everything it reports back. |
| Bridge authentication | `bridge_auth.py`, `extension/wallet/pair.js` | See below. |
| Redaction | `wallet/redact.py`, `wallet/events.py` | Every sink the daemon writes to goes through one scrubber: the event stream, the log, the page notes handed to the model, the debug and crash reports, the phone stream and MCP. Known secrets are matched in many encodings, and card, IBAN and token shapes are matched by pattern. |
| Shop core | `shop/` | The order is a frozen intent. The cart is read by extension code. A diff against the intent, a spending policy, a confirmation card with the exact total, and a single-use Pay permit. |
| Daemon gates | `nimbusd.py` | Pay classification by the extension, a cart-hash bound approval, source rules for answers, a re-read of the cart after the yes, limits, look-alike refusal, and refusal to type into secret fields. |

### Browser bridge authentication

The extension and `nimbusd` talk over a WebSocket on `127.0.0.1`. Any local program can open a socket to that port, so
the socket alone proves nothing. The protocol (implemented in `nimbus_bridge.py` and `extension/src/bridge/`):

1. The browser's `Origin` header must be `chrome-extension://...` (and, when `NIMBUS_EXTENSION_IDS` pins ids, one of them).
   This stops web pages, but a local program can forge the header, so it is only the first filter.
2. Pairing: the daemon makes a pairing code the first time it starts (`python3 nimbus_bridge.py pair` shows it, and the
   bar's `bridge_pair` shows it again). You type it into the extension's Options page once. Only a hello that carries the
   code is served; a wrong code is refused after a short delay.
3. Per-connection key: the daemon's welcome carries a fresh nonce, and both sides derive a key from the pairing code, that
   nonce and the install id (HMAC-SHA256). Nothing extra travels for it.
4. Pay tokens are signed with that per-connection key, name the cart hash, total, origin, tab and frame, expire after
   a minute, and are single use. The extension checks them itself before it will press a pay control, so a bug in the daemon
   or a forged call cannot press Pay. A token made for one connection is useless on another.
5. Frames over the size limit close the connection, and the daemon checks the bridge port is free before binding it.
6. The wallet is opt-in in the extension: its `nativeMessaging` permission is optional and Chrome only grants it on a click
   in Options. Without it every wallet fill is refused.

HONEST LIMIT: the pairing code is stored with mode 0600 in the Nimbus config folder, so any program running as you can read
it. This stops other users, web pages, other extensions and programs that merely connect to the port; it does not stop
malware running as you (threat T7). `bridge_forget` makes a new code and drops every connection, so each extension must pair again.
(`bridge_auth.py` still holds the pay-token maker and checker and the earlier challenge-response code, which the daemon no longer uses.)

### Where the secret can and cannot be

- Wallet service memory, as bytes in a buffer that is wiped after use, only while unlocked.
- The page, for the moment the extension writes it.
- Never: the model prompt or response, tool results, `nimbusd` logs, debug or crash reports, the event stream, the phone
  stream, MCP responses, screenshots sent to a model, or the audit log. The audit log records what happened (which handle,
  which origin, a cart hash) and never a value.

Typed text is also treated as sensitive: `web_type` into a password, card, OTP or similar field is refused, and when
typed text goes into a step event for such a field it is replaced by bullets.

### Threat model in short

| Threat | Defence |
| --- | --- |
| Prompt injection in a shop page tells the assistant to buy, reveal or send something | The model has no Pay or reveal tool. The page text is untrusted. Hidden instruction text is counted and shown on the card. A buy still needs your local yes. |
| Look-alike or redirected shop | Origin binding and look-alike detection. A redirect to a host with no navigation ticket gets no fill and no cart read. |
| Fee or item added after you said yes | The cart is re-read after the yes and hashed. Any difference cancels the purchase. |
| A replayed or forged "yes" (a stale card, a wrong hash, an MCP client, a phone) | Answers carry the cart hash and a source. A wrong hash, a stale card or a remote source cannot approve a pay card. |
| Another local program talks to the bridge or the wallet socket | Pairing code, per-connection pay-token key, per-role wallet tokens. |
| Model asked to leak a secret into a log or report | Redaction on every sink, plus canary-secret tests that sweep all of them. |

### What is not protected (honest limits)

- Malware running as your user can read the files that hold the bridge token and the wallet role tokens, read process memory,
  and drive your browser directly. Nimbus raises the cost; it does not defeat a compromised account. Use the OS keychain mode
  only if you accept that (it is weaker: any process as your user can unlock).
- The wallet unlocks with a master password or an external manager. A keylogger gets the password.
- Redaction can only match a secret it knows. A secret is registered while it is held in a live buffer; once wiped, a plain
  password that leaks through a bug cannot be recognized by value afterwards (card, IBAN and token shapes still are). The
  defence is not to let it leave the wallet in the first place; redaction is the second line.
- The daemon trusts the `source` stamp on commands it reads from its own stdin. The remote bridges (phone, MCP) must stamp their
  commands, and unstamped input is treated as the local bar. A bridge that forgets to stamp would be treated as local. This
  is a known gap to close in those components.
- If an extension build fails to mask a field in its page state, the daemon briefly holds that value in memory before it
  masks it for the model. The extension and the daemon both mask; neither is a proof against the other's bug.
- Merchant sites change. Page readers can go out of date, and Nimbus then stops rather than guesses. A merchant's terms may
  forbid automated ordering; see `docs/ordering.md`.
- Screenshots are pixels. The extension draws card-number, security-code, one-time-code and password boxes as bullets
  (a user-origin stylesheet the page cannot remove), but a field with an unusual name and no `autocomplete`, a secret
  shown as plain page text, and anything in another application are not hidden. Redaction cannot reach into an image.
- Redaction does not recognise a secret that was split across fields or messages, spelled out one character per event, or
  encrypted. A copied password from a manager Nimbus does not know is withheld from the clipboard note only when it looks
  like a password (one token, mixed character classes); a plain-word password is not recognised.
- The wallet and the daemon refuse core dumps and same-user ptrace on Linux (`PR_SET_DUMPABLE=0`, `RLIMIT_CORE=0`; set
  `NIMBUS_DEBUG=1` to skip it when debugging). On Windows Nimbus cannot switch off Windows Error Reporting dumps itself.
- The audit actions a daemon may append are fixed by the wallet service, so a refusal is recorded as a `confirm_yes` event
  with `outcome=refused` and a reason.

### Testing

`python -m pytest tests` runs everything, including `tests/e2e`: the real wallet service, the real bridge and a fake
extension against a saved mock shop (normal and hostile), a canary-secret sweep over every sink, a rogue WebSocket
client, replayed and forged pay tokens, and the extension-side checks. No real shop, card, account or vault is touched.
`node extension/tests/run_all.cjs` runs the extension's own tests.
