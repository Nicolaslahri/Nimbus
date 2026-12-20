# shop/merchants

Merchant identity and the page primitives of the model-driven shopper. **There are no per-site adapters and no per-site selectors.**
Every shop (Blinkit, Zepto, Instamart, Amazon.in, Flipkart, or any site or URL the user names) is shopped by the same code:
`shop/agent.py` (`ModelDriver`) over `shop/generic.py` (`GenericShopper`).

| file | what |
| --- | --- |
| `base.py` | `MerchantAdapter` (identity, origin gate, look-alike check), typed bounded results, money/fee/injection helpers, `FINAL_PAY_RE` and the other site-independent label rules |
| `sites.py` | `SiteHint`: **non-selector facts only** for shops Nimbus has met: display name, exact origins, search URL template, login mode. A hint only makes an order stop sooner when it is wrong |
| `__init__.py` | `KnownSite` (a hint as identity, no rules), `all_adapters`, `get_adapter`, `adapter_for_origin` |
| `routines.js` | the engine the extension runs in each frame (copy: `extension/wallet/routines.js`). Ops: `elements`, `page_lines`, `read`, `click`, `reveal`, `find_control`, `press`, `type_search`, `select` (a plain drop-down option), `scroll`. Pay controls are refused by every click/select/type, built-in, whatever the spec says |
| `engine.py`, `dom.py` | Python reference of the same engine and selector subset (tests, `MiniBrowser`); `tests/shop/merchants/test_merchants_js_parity.py` runs both in headless Chromium and compares |
| `driver.py` | `AdapterDriver`: adapter + browser host, the post-confirmation half of `shop.flow.Driver` (origin, pay control, handoff, result) |
| `../generic.py` | `GenericShopper`: bounded numbered view of the page's controls, blocked pay/sensitive controls, page lines, search-only typing, no wallet fill without an exact origin binding |
| `../agent.py` | `ModelDriver`: wait for the page to settle, search, let the model pick by number, add, open the cart, read it, stop at the card |

## How a site is shopped (the same for all)

1. `elements` lists the page's own controls (links, buttons, inputs, `role=button`, `onclick`, and a bare ADD / + / - whatever tag it is), with the nearest
   control each one sits in, so a product card and its own ADD are related without knowing any markup.
2. The driver polls that list until it stops changing (and has no "loading" label) before it decides anything.
3. Search: the hint's search URL if the shop has a plain one; otherwise the page's own search box (or the icon that opens it), typed through `type_search`.
4. The model chooses products (and, when text rules are not enough, the cart or add control) **by number**. Code checks: the control exists, is not blocked, the price is
   printed in or right after the product, the deterministic matcher (`shop.cart.pick_best`) ranks it, and an ambiguous pick goes to the user.
5. The cart is read as numbered text lines (`page_lines`); the model returns line numbers, code parses every amount and name from those lines.
6. `verify_cart`, policy and the confirmation card run as before. Pay is pressed only by `press_pay(permit)` after the user's yes.

## Site-independent safety rules (these are guards, not per-site knowledge)

* Output is bounded structured data (list caps, sanitised and truncated strings). Hidden text is never read. Page text reaches the model only as controls (labels) or,
  when reading a cart, as sanitised lines: injection-looking text is replaced, digit runs of five or more are masked. The model cannot invent a price.
* Pay is split in two label classes (`FINAL_PAY_RE`, `ADVANCE_RE`) that can never both match. `click` refuses anything final-looking by text, aria-label, title, value or
  form action, inside the page itself. `find_pay_control` only *describes* the control; `press_pay` re-finds it and checks the fingerprint taken when the cart was read,
  so a cart or control that changed after the user's yes is not pressed. A pay form that posts to another origin is unusable.
* Origin gate on every routine result (exact https origin; path prefix for shared hosts such as `swiggy.com/instamart`; payment frames only when expected). Look-alikes,
  punycode, bare IPs, http and credentials in the URL are refused with a reason.
* `type_search` writes only into a plain, non-sensitive search box (re-checked in the page) and never text that looks like a secret.
* Every failure ends the order as failed and is said in one plain sentence (`shop/explain.py`): the step, why, and what to do. Nothing is bought.

## Changing behaviour

Do not add selectors or class names. If a site needs help, improve the generic text rules in `base.py`/`generic.py`, the prompts in `agent.py`, or a `SiteHint`.
Keep regexes free of lookbehind and named groups (JS and Python must agree).

## Test coverage

Tested against fake pages that share no markup, a mock shop and Chromium parity of the routines. Not yet run on the real sites; see the live check list in the commit message.
