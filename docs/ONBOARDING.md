# Onboarding, Settings > Setup and error recovery

How a new user gets from install to a working command, how they get back to setup later, and how a failure turns into
one plain sentence with one button. The design source is `nimbus-onboarding-plan.md`; this page is the short version
for people working on the code.

## The flow

Steps in order. A step whose check is already fine (or does not apply) is not shown; the stepper marks it done.

| id | Screen | Required | Appears when |
|---|---|---|---|
| welcome | Welcome and trust | no | first run only |
| brain | Pick a brain | **yes** | no working brain |
| mic | Microphone | no | first run; hidden when the mic works |
| hotkey | Shortcut | no | the default key fails to register, or the user taps Change |
| voicereply | Spoken replies | no | an audio output exists and the mic step passed |
| connect | Browser and Premiere | no | browser not paired, or Premiere found and not installed |
| try | Try it | no | always last; it is the finish |

The typical path is three or four screens. Only the brain is required: without it Nimbus still runs simple commands
such as volume and timers, and typing is never blocked.

## Step states

The daemon reports each step as `ok`, `warn`, `fail`, `todo`, `skip`, `na` or `checking` in the `onboarding` event
(`steps[]` with `id`, `status`, `msg`, `required`, `applies`, `new`). Settings > Setup shows them as:

| Daemon status | Badge | Button |
|---|---|---|
| `ok` | Ready | Re-run |
| `fail`, `warn` | Needs attention | Fix |
| `todo` and required (brain) | Needs attention | Set up |
| `todo` and optional, or `skip` | Skipped | Set up |
| `na`, or `applies: false` | Not applicable | none |
| `checking` | Checking | none |

Every badge is a glyph plus words, never colour alone. A step added in a later version carries a small "New" tag and
never replays the wizard.

## Settings > Setup

`shell/ui/SetupPage.qml`, one `SetupPage/SetupRow.qml` per step. Each row has the step icon, title, badge, a one line
reason and one button.

- **Fix** sends `setup_fix {id}` when the step carries `fix.do`, otherwise runs the fix command of its error code
  (see below), otherwise opens the wizard in `single` mode at that step. Single mode shows that one screen and then
  returns to the page.
- **Set up** and **Re-run** open the wizard in `single` mode at that step.
- A banner at the top, "Nimbus can't answer yet. Fix the brain.", shows while the brain is not ready.
- **Run full setup again** emits `runFullSetup()`: the wizard from welcome, with optional steps shown even when ok.
- **Copy diagnostics** copies plain text: OS, onboarding version, phase, and each step with status, error code and
  message. Messages are redacted. It never contains keys or pairing codes.
- The Privacy card says what leaves the computer: voice is turned into text on this computer, requests are sent to
  the brain provider (or stay on this computer for a local model), and "Cloud: None" appears for local-only.

The page follows the SettingsWindow page contract (`sectionId`, `query`, `embedded`, `focusSetting(key)`). Host
wiring: feed `ob` from the `onboarding` event, connect `setupFix` to `ui.send("setup_fix", {id})`, `openWizard` to
the wizard in the given mode, `command` to the command vocabulary below.

## Re-running and resetting

- One screen: Settings > Setup > the row's button.
- Everything: Settings > Setup > Run full setup again, or `onboarding_set {op: "reset"}`.
- Leaving the wizard discards nothing; every change applied the moment it was made. Esc asks "Finish later?".
  Skipped steps never return to the wizard, only to Settings > Setup and as a contextual tip the first time they
  matter.

## Repair card

`shell/ui/RepairCard.qml`, driven by `onboarding.repair[]`. After an update, or when a check that used to pass
fails, it says "Something stopped working since the update: the microphone." with **Fix** and **Dismiss**. It names
only the broken pieces and never replays the wizard. Items are step ids or `{id, name?}`; the sentence uses the short
names in `Copy.steps`. Dismiss maps to `onboarding_set {op: "dismiss_repair", id}`.

## How errors map to messages

One chain, three files.

1. **Daemon**: `nimbus_onboarding/errors.py`. `classify(exc_or_text, ctx)` returns one code from `CODES`.
   It reads the exception type, `errno`, an HTTP status, and known message fragments; `ctx.source` (brain, mic,
   hotkey, bridge, and so on) breaks ties because the same words mean different things in different places.
   Anything it cannot place returns `unknown`. It never raises, whatever it is given.
   `describe(exc_or_text, ctx)` returns `{code, detail}`, which is the payload events carry.
2. **Secrets**: `sanitize()` blanks API keys, bearer tokens, `key=` and `token=` values, URL credentials, pairing
   codes (4-4-4) and long opaque tokens, collapses the text to one line and limits it to 300 characters. Pass keys the
   caller just handled as `ctx.secrets` to blank them even when they match no pattern. Always send `detail`, never
   the raw exception.
3. **UI**: `shell/ui/OnboardingWizard/Copy.qml` holds, for every code, a title, one sentence of body, a fix label, a
   fix command, a details hint, an icon and a tone (`danger` red, or `caution` amber for denied, conflicts and
   slower-but-working). `ErrorPanel` renders a code with the fix button, a Details toggle (the detail passes through
   `Copy.redact` once more) and an optional Retry.

```
{ev: "brain_result", ok: false, code: "key_invalid", detail: "401 invalid x-api-key ***"}
  -> ErrorPanel { code: "key_invalid"; detail: ... }
  -> "That key was not accepted" / "The provider says this key is not valid, ..." / [Paste a new key]
```

### Codes

| Code | Typical cause | Fix button |
|---|---|---|
| no_claude | `claude` not found | Get Claude Code |
| signin_failed, signin_timeout | sign-in refused, or not finished in time | Sign in again |
| key_invalid | HTTP 401, bad key | Paste a new key |
| key_forbidden | HTTP 403, no access to the model | Choose another model |
| no_network | DNS failure, unreachable network | Check again |
| rate_limited | HTTP 429, quota | Try again |
| server_unreachable | local server refused or timed out | Scan again |
| model_missing | server has no such model | Choose a model |
| mic_denied, mic_none, mic_busy | privacy setting, no device, another app has it | Open settings, Check again |
| voice_engine_failed | speech engine crashed | Restart voice |
| model_download_failed | speech model download stopped | Retry download |
| no_gpu_cpu_fallback | no usable GPU, running on CPU | Continue |
| hotkey_conflict, hotkey_register_failed | key taken, or the system refused it | Pick another, Choose a shortcut |
| uinput_missing, ydotool_missing | cannot type or click (Linux) | Fix permission, Install helper |
| screen_denied | screen capture declined | Ask again |
| bridge_port_busy | browser link port in use | Try again |
| pair_expired, ext_not_connected | pairing code too old, extension not seen | Get a new code, Pair again |
| premiere_missing, premiere_install_failed | Premiere not found, panel install failed | Check again, Try again |
| tts_unavailable | no voice engine | Keep text only |
| daemon_down | background process not answering | Restart Nimbus |
| unknown | anything else | Try again |

### Fix command vocabulary

A fix is one string, `verb` or `verb:argument`. `ErrorPanel` and `EmptyHint` only emit it; the step or page that owns
the screen runs it.

| Command | Meaning |
|---|---|
| `retry` | run the step's check again |
| `signin` | the existing sign-in command |
| `setup_fix:<check id>` | `ui.send("setup_fix", {id})` |
| `wizard:<step id>` | open the wizard in single mode at that step |
| `perm_open_settings:<id>` | `ui.send("perm_open_settings", {id})` |
| `rescan:<id>` | `ui.send("rescan", {ids: [id]})` |
| `open_url:<url>` | open in the default browser |
| `local_scan`, `pair_rotate`, `restart_daemon` | the matching daemon commands |
| `tts_set:off`, `tips_set:on` | set the preference |
| `dismiss`, `skip` | close the panel, skip the step |

## Empty states

`EmptyHint` is an icon, one title, one help line and one action, from `Copy.empty`: no servers found, no
microphone, no browser installed, no voices, no history yet, tips off.

## Writing copy

Calm, second person, sentence case. No exclamation marks, no emoji. The body is one plain sentence about what
happened, with no jargon and no terminal commands; the fix is one action, named by a verb. If the fix really is one
command, make it a copyable line behind the button rather than text in the sentence.

`tests/test_onboarding_errors.py` enforces this: every code in `errors.py` has a Copy entry and the reverse, bodies
are single sentences of 24 words or fewer, titles are sentence case, no `!` or emoji anywhere in `Copy.qml`, fix
commands use the vocabulary above, secrets never survive `sanitize()` and `classify()` never raises on garbage.

To add a code: add it to `CODES` and a rule to `errors.py`, add an entry to `Copy.qml` `errors`, add a case to
`tests/fixtures/onboarding/errors.json`, and run the test.

## Files

| Path | Role |
|---|---|
| `nimbus_onboarding/errors.py` | codes, `classify`, `describe`, `sanitize` |
| `shell/ui/OnboardingWizard/Copy.qml` | every string for errors, empty states and Setup |
| `shell/ui/OnboardingWizard/ErrorPanel.qml`, `EmptyHint.qml` | the two reusable surfaces |
| `shell/ui/SetupPage.qml`, `SetupPage/SetupRow.qml` | Settings > Setup |
| `shell/ui/RepairCard.qml` | the repair card |
| `tests/test_onboarding_errors.py`, `tests/fixtures/onboarding/errors.json` | tests and fixture |
