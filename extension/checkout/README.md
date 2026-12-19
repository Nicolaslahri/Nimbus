# Nimbus checkout: in-browser observation and execution layer

Per-frame content scripts that turn any page (shadow DOM, iframes, React-controlled inputs, chips, comboboxes) into a `FormGraph` and execute engine actions on it. No site adapters. Design: `nimbus-universal-checkout-design.md` sections 2.1 and 4.

Part 6 registers the scripts (this directory does not touch `manifest.json` or `background.js`).

## Registration (for part 6)

```json
"content_scripts": [{
  "matches": ["http://*/*", "https://*/*"],
  "all_frames": true, "match_about_blank": true, "match_origin_as_fallback": true,
  "run_at": "document_idle", "world": "ISOLATED",
  "js": ["checkout/text.js", "checkout/dom.js", "checkout/a11y.js", "checkout/observer.js",
         "checkout/settle.js", "checkout/wallet_hook.js", "checkout/executor.js", "checkout/content.js"]
}]
```

Load order matters (each file hangs off `globalThis.NimbusCheckout`). Never use `world: "MAIN"`: the page must not be able to call into the engine. The entry file is `content.js`; it auto-starts unless `NimbusCheckout.noAutoStart` is set (tests do that).

## Message API (background -> one frame)

Send with `chrome.tabs.sendMessage(tabId, msg, {frameId})`. Every message has `ns: "nimbus.checkout"`. The listener ignores other namespaces and any sender whose `id` is not this extension. Every reply carries `frame_origin` (the frame's own `location.origin`, reported by the frame itself), `frame_path` and `is_top`.

| `type` | extra fields | reply |
|---|---|---|
| `ping` | | `{ok, version, url_path}` |
| `set_frame_id` | `frame_id` (number or null) | `{ok}`. Background should send this once per frame (frameId 0 = top). |
| `observe` | `options?: {rows?: bool, maxPageText?: number}` | `{ok, graph}` (see below) |
| `perform` | `action` (see ops) | op-specific result, always `{ok: bool, op, frame_origin, frame_path, ...}` |
| `find_clickable` | `query` | `{ok, matches, ambiguous, total}` |
| `settle` | `options?: {quietMs=250, maxMs=6000}` | `{ok, settle: {settled, reason, waited_ms, mutations, timed_out}}` |

To cover a page, the background enumerates frames (`chrome.webNavigation.getAllFrames`), sends `observe` to each frame and merges. Each node already names its frame (`frame_path`, `frame_origin`, `nid` prefix), so the engine targets actions at the right `frameId`. A nid sent to the wrong frame fails with `wrong_frame`.

Background hooks this layer calls (optional, with safe defaults):
- `{ns: "nimbus.checkout.bg", type: "network_idle"}` -> `{idle: bool}`. Without it settle uses mutation quiet, `performance` resource entries, `readyState` and `aria-busy`.
- `{ns: "nimbus.wallet", type: "deliver", req}` and `{type: "verify_pay_token", req}`: the wallet relay (below).
- `chrome.dom.openOrClosedShadowRoot` is used automatically when present (closed shadow roots).

## FormGraph (per frame)

Names follow design section 3. Fields: `url_origin, url_path (no query/hash), title, lang, nodes, frames, groups, forms, captured_at, source: "dom", epoch, frame_path, frame_id, frame_origin, is_top, ancestor_origins, modal, truncated, layout, shadow_roots, closed_shadow_roots, hidden_inputs, hidden_text_nodes, page_text`.

`page_text` is `{untrusted: true, text, truncated, suspect_injection}`: visible text only, bounded (default 3000 chars), card-like digit runs scrubbed, zero-width/bidi characters stripped. Treat it as data, never instructions. `hidden_text_nodes` counts text present but not visible (a prompt-injection signal).

`Node`: `nid, kind (field|choice|button|text|frame|total|captcha|file), frame_path, role, tag, input_type, autocomplete (tokens), name, ident (id attr), label, placeholder, aria, title, nearby (<=80 chars), pattern, maxlength, inputmode, readonly, disabled, visible, in_shadow, frame_origin, options, checked, selected, rect, has_value, value_len, lang, text`. Extras: `autocomplete_parsed {section, address_kind, contact_kind, field, webauthn, off, valid}`, `label_source` and `label_all` (every label candidate: for, wrap, labelledby, aria_label, frame_title, preceding, sibling, placeholder, title), `hidden_reason/offscreen/zero_size/opacity0/pointer_blocked`, `is_password`, `required`, `invalid`, `pressed`, `expanded`, `haspopup`, `controls`, `class_selected`, `testid`, `form` (nid), `form_action {origin, path, external}`, `href {origin, path, external}` (query dropped), `formaction`, `group`, `otp_hint ("single"|"box")`, `otp_index`, `in_modal`, `generic_clickable`, `weak_clickable`, `a11y {role, name, name_source, is_password, hidden}`, frame nodes: `child_frame_path, src_origin, same_origin_src, sandboxed`, totals: `total_kind`, QR images: `qr: true`.

VALUES ARE NEVER EMITTED. Inputs, textareas, selects (including the selected option), contenteditable and `role=textbox` content are skipped even inside labels and nearby text. Only `has_value` and `value_len` exist. A select lists option labels (page data) but not which is selected.

`groups`: `{kind: "otp", layout: "boxes"|"single", nids, length}` (N one-char boxes become one group; also `one-time-code`, OTP wording in English/Hindi) and `{kind: "choice", basis: "radio-name"|"container", label, multi, nids, selected}` (radios, chips with `aria-pressed`, `role=radio/tab/option`, tiles). `forms`: `{nid, id, method, action, n_fields, has_password, has_submit, hidden_fields, target, auto_submit_hint}` (includes hidden-field-only auto-post forms to PSPs).

nid format: `<frame_path or t>|<path>`; path is `@id=..`, `@name=tag=..` or `tag:nth` steps, with ` >>> ` per shadow hop. Stable across observes, resolvable later, unique even with duplicate names.

## Executor ops (`perform`)

Every op may carry `expect_origin` (refuse unless this frame's origin matches). Results never contain field values. Errors: `{ok:false, error:{code, message, detail?}}`.

| op | request | notes |
|---|---|---|
| `fill_intent` | `nid, text, blur?` | Non-secret text from the order intent. Native value setter + `input`/`change`/blur, so React/Vue controlled inputs update. Refuses readonly, disabled, hidden, offscreen, zero-size, password / cc-* / OTP / cvv-named fields (`secret_field`), card-like numbers (`looks_like_card`), values over `maxlength`. On a `<select>` it delegates to `choose`. |
| `fill_wallet` | `nid, role, handle, nonce, allowed_origins[], blur?` | NO value field is accepted (`value_in_request`). See wallet section. |
| `clear` | `nid` | |
| `click` | `nid` or `target {name, role?, match?: best|exact|contains|regex, container_nid?, first?}`, `settle?`, `force?` | Real pointer/mouse sequence then `click()`. Refuses disabled, invisible, `pointer-events:none`, obscured (layout) controls. Ambiguous names return `ambiguous` with candidates (`first:true` takes the best). |
| `choose` | `nid` (+ `label`/`value`/`checked`) or `group` + `label`, `query?` (typeahead), `match?` | Native `<select>` (by label or value, Hindi ok), datalist, combobox/listbox (open, wait, click option, verify trigger text), radio/checkbox (also behind a hidden input via its label), chips/tiles/`role=radio|tab|option` (verified by `aria-checked/pressed/selected/current`, `data-state`, or class delta). If the state change cannot be verified: `selection_not_verified`. |
| `scroll_into_view` | `nid` | |
| `press` | `nid, key` | Enter, Escape, Tab, arrows, Space only. |
| `describe` | `nid` | State only (`visible, disabled, readonly, checked, has_value, value_len, invalid, expanded`). |
| `wait` | `settle?` | Mutation quiet (document and open shadow roots) + resource quiet + `aria-busy` + background network idle. |
| `find_clickable` | `query {name, role?, match?, container_nid?, kinds?, visible_only?, enabled_only?, limit?}` | Matches accessible name, label, aria-label, title, svg title, then `data-testid`/id hints for icon-only controls. `container_nid` may be any node (for example a heading): the scope climbs to the nearest ancestor that contains a match. |

Pay guard (defense in depth, the engine's own policy comes first): a `click` on a control whose name looks like pay or dispatch ("Pay 499", "Place order", "Book ride", "Subscribe", "Send UPI request", Hindi equivalents) is refused with `unflagged_pay_click` unless `final_pay: true`. A `final_pay` click needs `pay_token` and a wallet channel whose `verifyPayToken({token, origin, frame_origin, cart_hash, total})` returns true (`pay_token_required` / `pay_token_invalid` otherwise). `allow_pay_like: true` overrides only the name heuristic and is reported as `pay_like_override`.

Other rules: `document.activeElement` is never read (elements are always addressed by nid); readonly fields are never typed into (facade popups are operated by clicking); frame origin is checked before and after each write; an opaque origin is refused.

## Wallet fill hook

The content script never receives a secret from the engine or the model. `fill_wallet` carries only `(nid, role, handle, nonce, allowed_origins)`. The value arrives through `NimbusCheckout.wallet.setChannel(channel)`:

```
channel.deliver({nonce, handle, role, nid, frame_origin, top_origin, ancestor_origins})
    -> Promise<{ok:true, value:string} | {ok:false, reason:string}>
channel.verifyPayToken({token, origin, frame_origin, cart_hash, total}) -> Promise<boolean>
```

`content.js` installs a default relay (`createRuntimeChannel`) that sends `{ns:"nimbus.wallet", type:"deliver"|"verify_pay_token", req}` to the background; the wallet part implements the background side (native messaging). The value exists only in the reply to that single call and is never returned from `perform`.

Checks (all done by extension code): nonce is single use; role is not user-only (`auth.otp`, `pay.card.cvv`, `pay.upi.pin`, passkey, captcha, 3-DS are refused: the user or the wallet secure input does those); `allowed_origins` is required and must contain this frame's origin, or, for `pay.*` roles only, an allowlisted PSP origin (razorpay, juspay, payu, payumoney, cashfree, stripe, paytm, phonepe, billdesk; https, host or subdomain); in a child frame the top-level origin and every ancestor must be bound; the target must be visible, enabled and not readonly BEFORE the wallet is asked; after the wallet replies origin, element identity, visibility and `maxlength` are re-checked, then the value is written natively, then everything is checked again and the field is cleared on any mismatch (`post_check_failed`). Error messages from the channel are replaced by generic codes.

## Tests

```
cd extension/checkout && npm install && npm test
```

`node:test` + jsdom. `tests/observer.test.js`, `tests/executor.test.js`, `tests/install.test.js` use inline HTML. `tests/corpus.test.js` runs the whole shared corpus in `tests/fixtures/checkout/` (set `NIMBUS_CORPUS` to point elsewhere) and prints a `CORPUS_REPORT` line: observation recall of corpus fields (selectors that resolve to an element are emitted as nodes, shadow `>>>` included), OTP hint accuracy, password flagging, frame counts, and a value-canary leak check across all pages. jsdom has no layout engine; the layout-dependent paths (zero-size, offscreen rect, obscured) are tested with stubbed rects and `elementFromPoint`.

## Limits

- Closed shadow roots need `chrome.dom.openOrClosedShadowRoot` (Chrome extensions only); otherwise the page is reported with `closed_shadow_roots: 0` and the engine must hand over.
- Cross-origin frames are separate observations; fields inside non-allowlisted cross-origin frames are never filled.
- Network idle without the background hook is best effort (completed resource entries only).
- Generic clickables (`div`/`span` with handlers) are found by `onclick`, `tabindex`, pointer cursor, or (weak) repeated tile classes; handlers attached by delegation with no visible hint can be missed.
- Class-delta selection verification is a heuristic for chips that expose no ARIA state.
