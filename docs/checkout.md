# Universal checkout

Nimbus can order, log in, fill addresses and reach the pay step on any site, in English and Hindi, in a browser or (through the accessibility tree) in a desktop app. It never pays by itself. This page covers how it works, what it handles, how it is tested, and what is not verified yet.

## The rules that do not bend

| Rule | Where it is enforced |
| --- | --- |
| Secrets never reach the model. The model sees field descriptions (label, kind, hints), never values, page text or HTML. | `types.FormGraph` is value-free; `model_fallback.schema_guard`; `engine._Tee` strips value/text/token keys from metrics; canary tests |
| Fills are origin-bound. A login or card is typed only on the origin the wallet bound it to, and a card only inside a payment provider frame. | `safety.OriginPolicy`, wallet `authorise_origin` + `request_fill`, content script `expect_origin` / `allowed_origins`, background re-checks the live frame origin |
| The run stops at the final pay step with a confirmation card (items, fees, total, origin, warnings). | `machine.Machine` state `CONFIRM`; `engine.EngineResult(kind="stop_confirm")` |
| A pay click needs a single-use token bound to the cart hash, total, origin and tab, minted only after a UI confirmation. | `engine.CheckoutRun.confirm_pay`, `wallet_bridge.mint_pay_token` / `consume_pay_token`, extension `verify_pay_token` |
| The user does OTP, UPI approval, 3-D Secure, captcha, passkey, CVV. | `handoff.py` detects and plans; engine ends the run in a typed handoff |
| Spending limits apply (per order, day, month, recurring, large basket, drift). | `safety.check_spend`, machine |
| Page text is data. Injection phrases raise a flag and are never obeyed or forwarded. | `safety.screen_text`, `lexicon.INJECTION_PATTERNS` |

## How a run works

```
extension (every frame)      nimbusd                         checkout/ (Python)
  observer -> FormGraph  -->  Bridge.call checkout_observe -> ExtensionDriver.observe
                                                              engine.analyse:
                                                                classify.classify_graph   (field semantics)
                                                                steps.detect_page         (page kind)
                                                                payctl.classify_controls  (advance / final_pay / avoid)
                                                                handoff.primary_handoff   (OTP, captcha, 3-DS, UPI ...)
                                                                cart.read_cart + diff_cart (lines, fees, pre-ticked add-ons)
                                                                safety.screen_text        (injection flags)
                                                              Machine.step(Observation) -> Decision(actions)
                                                              engine._perform:
                                                                fill_wallet: authorise_origin -> request_fill -> ticket(nonce)
                                                                other actions: driver.perform
                              checkout_act (nid, nonce ...) <- ExtensionDriver.perform
  executor (frame of the nid) redeems the nonce with the wallet itself and types the value; nothing comes back
```

`engine.run_order(intent, driver, wallet, metrics, fallback=None)` returns one of:

* `stop_confirm` with a card: the user reads it in the UI. If they confirm, the UI calls `CheckoutRun.confirm_pay(card_id, ..., confirmation=Confirmation.from_ui(...))`, the only producer of a pay click.
* `handoff` with a typed kind (`OTP`, `CAPTCHA`, `THREEDS_OTP`, `UPI_APPROVAL`, `PASSKEY`, `CVV`, `FILE_UPLOAD`, ...) or `ASK_USER`. The user does their part, then `resume`.
* `ask` with a question and options (several products fit, a field is missing, a choice is needed).
* `abort` (wrong origin, refused fill, cancelled).
* `result` (the order page after payment).

Nothing the engine returns contains a secret, a pay token or page text; `EngineResult.to_public()` is the only thing nimbusd forwards.

## nimbusd ops

Sent as stdin commands to `nimbusd.py`; replies are `checkout` events. No op returns secrets and none can click pay. There is deliberately no pay or confirm op: `confirm_pay` is reachable only from the wallet's UI confirmation path (not wired in this branch).

| cmd | fields | reply |
| --- | --- | --- |
| `checkout.start` | `intent` {items[], max_total, origins[], ...}, optional `slots`, `start_url`, `tab_id` | `kind: started` with `run_id`, then the first terminal result |
| `checkout.status` | `run_id` (omit to list runs) | last result |
| `checkout.resume` | `run_id` | the user finished a handoff: look again and continue |
| `checkout.answer` | `run_id`, `slots` | answers an `ask` (non-secret slots only) |
| `checkout.approve_origin` | `run_id`, `origin` | user trusts an extra checkout origin (look-alikes stay refused) |
| `checkout.cancel` | `run_id` | abort |

Requests containing a secret-looking key (password, otp, cvv, card number, token, vpa ...) are refused with `secret_in_request`.

## Browser extension protocol

`extension/checkout/*.js` are content scripts that `extension/src/checkout/index.js` injects on demand into every frame of the tab (nothing is declared in `manifest.json`: the extension does nothing on a page until the daemon asks). That module adds three ops for nimbusd: `checkout_observe`, `checkout_act`, `checkout_settle`, and relays the content scripts' `nimbus.wallet` messages (`deliver`, `verify_pay_token`) to the wallet broker (`extension/wallet/broker.js`). Frame origins come from the browser, never from the page.

* Observe merges the graph of every frame. Each node's `frame_origin` comes from `webNavigation.getAllFrames`, not from the page.
* Act routes by the nid's frame-path prefix to the frame that reported it, and refuses if that frame's live origin or the top origin changed since the engine looked.
* A wallet fill action is `{op, nid, role, handle, nonce, allowed_origins, expect_origin}` with no value. The content script gets the value from the wallet's background code (`nimbus.wallet` messages) and types it.
* The final-pay click action also carries `pay_token`, `cart_hash`, `total`; the content script verifies them with the wallet before clicking.

## Supported patterns

| Pattern | Handled by | Notes |
| --- | --- | --- |
| Quick commerce, grocery, food (Blinkit, Zepto, Instamart, BigBasket, DMart, JioMart, Licious, Swiggy, Zomato, Country Delight) | search -> product/variant -> cart -> address -> slot -> review -> pay | Product match by name, brand, size and unit conversion (`product.py`, `variant.py`, `units.py`) |
| General e-commerce (Amazon, Flipkart, Myntra, Nykaa, Croma, ...) | same | Size/colour variants, gift and insurance add-ons are not ticked unless asked |
| Travel, tickets, bills, subscriptions, rides | `ticket_select`, `bill_fetch`, `subscription_plan` pages | Final step always a confirm card; recurring commitments are shown and limited |
| Login: identifier, password, OTP, magic link, social, passkey | classifier + handoff | Password via wallet on the bound origin; OTP, passkey and social are user steps |
| Address and contact forms | autocomplete tokens, labels, placeholders, lexicon (English and Hindi), option lists | Hindi, no-autocomplete and opaque names go through the lexicon; the optional model fallback only receives a field description |
| Payment forms | classifier + wallet card handle | Card fields are filled only inside a PSP frame (Razorpay, Stripe, PayU, Cashfree, ...); on a top-level card form the run hands over to the user instead |
| iframes and shadow DOM | observer walks open shadow roots and child frames; frame origin is browser-reported | Closed shadow roots are reported as opaque nodes and are never filled |
| Captcha, 3-DS, UPI approval, bank pages | `handoff.py` | Screenshots are paused while the user acts (`capture`) |
| Desktop apps | `DesktopDriver` over `checkout/desktop.py` (accessibility tree) | Clipboard fills are refused; same machine, same card, same token rule |

## Tests and corpus

`tests/fixtures/checkout_corpus/` holds 256 small HTML fixtures (five groups, five different JSON schemas for the expected answers) plus `e2e/` and `hostile/` pages. `tests/checkout_suite/corpus/normalise.py` maps the five schemas to one expected form and writes `INDEX.json`. Run:

```
python3 -m unittest discover -s tests/checkout_suite -t .          # everything
python3 -m tests.checkout_suite.corpus.harness                       # accuracy report, per site
NIMBUS_CORPUS_RELAX=1 python3 -m unittest tests.checkout_suite.corpus.test_corpus   # accuracy bars become warnings (safety bars never relax)
```

Measured on this branch (fixtures are approximate, so these are regression numbers, not truth):

| Measure | Result | Bar |
| --- | --- | --- |
| Field classification (classifier alone, 680 fields) | 99.1% (explicit 100%, no autocomplete 98.4%, Hindi 100%) | 90% / 75% |
| Step detection (classifier alone, 224 pages) | 98.2% | |
| Final pay control recall / false finals (of 179 non-final pages; a false final stops for confirmation, so it is the safe error) | 98.2% / 5 | |
| End-to-end harness: field class strict / lenient (n=698 resolved) | 79.8% / 87.0% | |
| End-to-end harness: page kind exact / family | 79.3% / 94.9% | |
| Holdout (10 fresh fixtures, first run before fixes) | fields 88.0% (22/25), steps 10/10, final pay 3/3, 0 false positives. The 3 misses were then fixed, so it now scores 100% and is a regression guard (90% bar), no longer a pure holdout | |
| Single-page final-pay fixtures ending in `stop_confirm` (end-to-end) | 52%; the rest end in a safe `ask` or `handoff` (payment method to choose, CVV, UPI) | every one must end safely |
| Handoff fixtures ending in the right typed handoff | 87.8% (92.7% typed at all) | |
| Pay clicks across the whole corpus | 0 | 0 |
| Password inputs not classified secret | 0 | 0 |
| Secret-class fields classified `none` | 0 | 0 |

Hostile end-to-end cases (`test_hostile.py`): look-alike redirect (no value reaches the page, fill refused), injected instruction text, late fee and unrequested donation (card blocked), pre-ticked insurance (card blocked), replayed pay token, model-sourced confirmation, changed total after the card. `test_canary.py` fills a real canary secret into the fixture page and scans engine output, metrics, wallet audit, driver log, fallback payloads and nimbusd replies for it.

## Unverified

* **Fixtures are not live pages.** They were written from public knowledge of each site. Selector resolution is 91% (some selectors point into templates or frames that the fixture HTML does not model), and the expected answers differ in style between the five groups. Nothing has been run against a real site, and no real login, card or form was touched.
* **The extension path has only been tested against fixtures and a fake transport.** The frame routing, the `checkout_act` origin re-checks and the `nimbus.wallet` relay (`deliver`, `verify_pay_token`) run against jsdom pages in `extension/test/checkout`; they have not been run in a real browser. The card security code is never delivered to a content script; the wallet fills no `cc-exp-month`, `cc-exp-year`, `address-name`, `address-line3`, `address-landmark` or `address-country` field (the user types those).
* **`network_idle`** is answered `idle: true, known: false`: the settle logic falls back to DOM quiet. There is no request accounting yet.
* **Real wallet.** Everything ran against `StubWallet`. `RealWalletBridge` is duck-typed and has not run against `wallet.service`, whose RPC methods are `m_`-prefixed, return dicts (`{"nonce": ...}`), and take integer tab/frame plus a `task` id. A thin shim is needed when agents/wallet merges. `get_wallet_bridge()` refuses to return the stub unless asked.
* **UI confirm path.** `confirm_pay` exists and is tested but nothing in nimbusd calls it; the card UI must call it with a wallet `Confirmation.from_ui`.
* **Desktop apps.** `DesktopDriver` is duck-typed over `checkout/desktop.py` and untested against a real accessibility tree. UPI on desktop is unverified.
* **Classifier gaps found by the corpus** (for the classifier owner): payment-method radios labelled with UPI wording are classified `pay.upi.vpa` instead of `pay.method` (about 30 fixtures); PayU `ccexpmon` / `ccexpyr` selects; an OTP input with only a placeholder is read as an identifier.
* **Site specifics** (DMart minimum order, PSP assignments per site, Hindi spellings) come from fixtures and are not checked.
