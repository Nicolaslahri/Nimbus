# Nimbus on your phone

Use Nimbus from your phone: type a task, hold to talk, share a page or photo into it, watch it work, answer its questions, and (if you allow it) look at your PC screen. The phone talks directly to your PC. There is no Nimbus server in the cloud and no account.

Nimbus on the phone is a web app (a PWA). You open an address on your PC in the phone's browser and add it to the home screen. Nothing is installed from an app store.

## What it does

| You do | What happens |
|---|---|
| Type a task | Runs on the PC exactly like a task from the bar. The phone shows the steps live. |
| Hold the mic and speak | The clip goes to your PC, is turned into text there (local speech model), and is deleted at once. |
| Share a link, text or photo to Nimbus | Waits in a quarantine inbox on the PC until you pick an action. Sharing alone never starts a task. |
| Nimbus asks "Send this?" | A card appears on the phone and on the PC. The first answer wins. |
| A destructive action is about to happen | The phone shows a countdown with Cancel or Send now. |
| Ask to view the screen | Your PC asks first, shows a light on the bar the whole time, and stops on its own. View only. |

## Turn it on

It is off by default. Nothing listens until you turn it on.

1. Install Tailscale on the PC and on the phone, and sign both in to the same tailnet. This is how the phone reaches the PC from anywhere without opening your router.
2. Open Nimbus settings (the sliders button, or say "open settings"), choose **Phone** and turn on **Allow phones to connect** (on Windows it is in the tray menu too). Or set `"phone": {"enabled": true}` in the Nimbus config. Only the literal `true` turns it on.
3. For a real HTTPS address (needed to install the app, use the microphone and get notifications), let Tailscale front the gateway. In the config set `"tls": "serve"` and run once on the PC:

   ```
   tailscale serve --bg --https=8443 http://127.0.0.1:8790
   ```

   Nimbus can run this for you. It uses `serve`, never `funnel`, so the address is reachable from your tailnet only, never from the public internet. Your phone then opens `https://<pc-name>.<tailnet>.ts.net:8443`. HTTPS certificates must be enabled for the tailnet (Tailscale admin console, DNS page).
4. Press **Pair a phone** on the Phone page. A QR code appears on the PC. It is valid for five minutes and works once.
5. Scan it with the phone camera. The phone shows a short fingerprint of its key, for example `A1B2-C3D4-E5F6`, and the PC shows a card with the same fingerprint. Check they match, then approve on the PC.
6. In the phone browser use **Add to Home Screen**.

To remove a phone, open Settings, Phone, and press **Forget** next to it (press twice to confirm). Its connection is closed immediately and its key stops working.

### Config reference (`phone` section)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Master switch. Off means no listener at all. |
| `port` | `8790` | Local port. `0` picks a free one (tests). |
| `tls` | `"auto"` | `auto`, `serve`, `self-signed`, or `off`. `serve` listens on loopback only and lets Tailscale add HTTPS. |
| `serve_port` | `8443` | HTTPS port used by `tailscale serve`. |
| `allow_lan` | `false` | Also listen on your home network address. Explicit opt-in. |
| `allow_http` | `false` | Allow plain HTTP on the LAN. Explicit opt-in. |
| `allowed_hosts` | `[]` | Extra Host header values to accept. |
| `quick_actions` | none | List of `{id, prompt}`. The phone can run these by id only. |
| `attach_roots` | none | Folders a phone task may attach files from (the share quarantine is added). |
| `max_ws_per_device` | `3` | Open connections per phone. |

## Security model

Security comes first, so the defaults are closed.

**Where it listens.** Loopback always, plus the Tailscale address when Tailscale is up. Never `0.0.0.0`. The home network address is used only with `allow_lan`, and plain HTTP there only with `allow_http` on top. With `tls: "serve"` the gateway itself listens on loopback only.

**Who can talk to it.**
- Pairing needs the one-time QR secret, shown on your PC, valid for five minutes, burned on first use. Five wrong guesses close the window.
- Each phone makes its own key (ECDSA P-256) inside the browser. The private key is not exportable and never leaves the phone. The PC stores only the public key.
- Every request after pairing is signed: method, path and query, timestamp, a random nonce, and a hash of the body. The PC rejects a timestamp more than 60 seconds off, a repeated nonce, and any change to the request. An unknown phone, a bad signature and a revoked phone all get the same plain `401`, so nothing can be probed.
- WebSockets start with a single-use 30 second ticket and then a challenge the phone signs, so a leaked ticket alone is useless.
- Hosts and origins are checked (guards against DNS rebinding and other websites calling the PC), bodies have size caps, and static files are served with `nosniff` and a strict content security policy.
- Rate limits and lockouts apply per address and per phone. A phone that is too slow is dropped, never waited for. At most five phones can be paired.

**What a phone may do.** Only the actions in a fixed list: start or cancel a task, answer a question, push-to-talk, ask to view the screen, share, run a quick action. Quick actions run a prompt you configured, picked by id. A phone cannot send its own command text to a shell. Secrets and your home path are scrubbed from text before it is sent to the phone.

**Dangerous actions.** Ordinary confirmations can be answered on the phone. Actions the PC marks extreme (deleting, paying, sending to new people, system changes) need a fresh signature made on the phone within 30 seconds, from a deliberate press and hold. If the phone cannot provide it, the card says to approve on the PC. Either device can answer and the first answer wins; the other sees where it was handled.

**Screen view.**
- Off by default. It must first be allowed in settings on the PC.
- Each session is requested by the phone and approved only on the PC. The phone cannot approve itself.
- While it runs, the bar shows a light. If the light cannot be shown, the view does not start.
- It stops after a time limit or idle period, when the screen locks, when the phone disconnects, or when you say the stop phrase or press the kill switch. After a kill, it stays off until you clear it on the PC.
- View only. The phone cannot click or type on the PC.

**Shares and audio.** Shared files are checked by content, photos are re-encoded, and nothing is opened or run. They sit in a private quarantine folder, labelled as untrusted data when passed to the task, and are swept after 15 minutes if you pick no action. Voice clips live in a private folder and are deleted when the text exists.

**No cloud relay.** There is no Nimbus server in the middle. Traffic goes phone to PC over your tailnet (WireGuard). Notifications are the one exception, see below.

**Notifications.** Optional. Web Push goes through the browser vendor's push service (Google or Apple), as for any web app, and carries no task text, only "Nimbus needs you". For a setup with no third party, you can point it at your own ntfy server instead.

**Files on the PC.** Device keys, the server secret and the consent file are created readable by you only (mode 600).

## Limits

- **iPhone and iPad.** Safari does not support the share target, so "Share to Nimbus" from other apps is not available. Use the Share Sheet shortcut that Nimbus can generate (a Shortcut that posts to a share-only token), or paste into the app. Web Push works only after you Add to Home Screen, on iOS 16.4 or newer, and notification buttons are not available, so tapping opens the card instead. Recording uses MP4/AAC, which the PC converts with ffmpeg.
- **Microphone, install, service worker and notifications need HTTPS.** Use `tls: "serve"` or a Tailscale certificate. A self-signed certificate works for typing, but the browser may refuse to install the app or use the microphone.
- **Plain HTTP** is for loopback and the tailnet only, where the tailnet already encrypts.
- **The PC must be awake** and Nimbus running. A phone that reconnects replays what it missed, up to the last 500 events; after a PC restart it gets a fresh snapshot instead.
- **One screen session at a time**, about one frame a second, no sound.
- **Voice** needs `ffmpeg` and the local speech model on the PC. The phone's own speech recognition is an opt-in switch because it sends audio to Google or Apple.
- **Several phones** can connect at once (up to five paired). A confirmation answered on one closes on the others.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The QR says the code looks damaged or is for a different address | The QR was opened through a different hostname. Open the link from the PC's own QR. |
| "Too many attempts" | The address was locked out after wrong codes. Wait a minute and show a new code. |
| Phone says "Waiting for PC" | PC asleep, Tailscale off on either side, or phone disabled in the PC settings. |
| "Check this phone's clock" | The phone's clock is more than 60 seconds off. Turn on automatic time. |
| No microphone button | The page is not HTTPS. Use `tls: "serve"`. |
| Screen view says "isn't running" | It is not allowed in PC settings, the screen is locked, or the kill switch was used. |

## Tests

Everything runs on `127.0.0.1` with random ports and `QT_QPA_PLATFORM=offscreen`. No window opens and nothing is exposed.

```
python -W ignore -m unittest tests/phone/test_service.py                 # the real wiring end to end: pair, task, confirm, share, audio, screen view
python -W ignore -m unittest tests/phone/test_auth.py tests/phone/test_bridge.py \
    tests/phone/test_gateway_stack.py tests/phone/test_security.py      # signatures, replay, skew, revoke, rate limits,
                                                                        # bind policy, first-answer-wins, ring replay, filter
python -W ignore -m unittest tests/phone/e2e/test_e2e.py                # headless Chrome at 390x844 against a real gateway
```

The browser tests need Chrome or Chromium (`google-chrome-stable`) and skip themselves when it is missing. Set `NIMBUS_E2E_SHOTS=<folder>` to keep screenshots of each screen. They cover pairing (approve, deny, wrong code, lockout, replay, revoke), chat and the step feed, offline queue and replay, confirm and review cards, the hold-to-approve signature, the share target, push-to-talk, and screen view opt-in with the PC-side light.

Tests that are marked `KNOWN_MISMATCH` or `expectedFailure` record a real disagreement between two parts. They start failing the right way the day the disagreement is fixed, and then the marker should be removed.

## The quick task page

Settings, Phone also has **Quick task page**: a plain web page (no app) for sending a task and reading the result. Switch on **Allow the task page**, press **Pair a phone** under it, open the address on the phone and type the one-time code (or scan its QR code). It listens on your Tailscale or home network address only, runs tasks with the delete guard on, and the phone cannot say yes to a payment. **Forget** removes a phone from it.
