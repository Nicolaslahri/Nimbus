# shop/merchants

Merchant adapters: what a shop's pages look like, as versioned selector sets that run as extension-side DOM routines.

| file | what |
| --- | --- |
| `base.py` | `MerchantAdapter`, typed bounded results (`Candidate`, `CartRead`, `PayControl`, ...), money/fee/injection helpers, `pick`, `match_address` |
| `routines.js` | the engine the extension runs in each frame. Reads, clicks and focuses; **no op writes into a field** |
| `engine.py`, `dom.py` | Python reference of the same engine and selector subset (tests, `MiniBrowser`) |
| `blinkit.py`, `zepto.py`, `instamart.py` | phone-OTP quick commerce (shared rule builder `_qc.py`), ETA instead of slots |
| `amazon_in.py`, `flipkart.py` | marketplaces: password or OTP login, delivery slots, saved payment *selection* (never filling) |
| `driver.py` | `AdapterDriver`: adapter + browser host, shaped like `shop.flow.Driver`; adapter errors become short `DriverError` reason codes |
| `../generic.py` | model-driven shopper for unknown merchants: always first-time, bounded numbered controls, pay blocked, no wallet fill without an exact origin binding |

## Rules the code enforces

* Output is bounded structured data (list caps, sanitised and truncated strings). Hidden text (display none, aria-hidden, off-screen, opacity 0,
  font-size 0, clipped, scaled to 0) is never read. Raw page text never goes to the model.
* Fail closed: a missing anchor, zero cards without an empty-state message, rows missing required fields, a cart line without a quantity or
  price, no total: all raise `AdapterOutOfDate` ("adapter out of date"). Nothing is guessed.
* Origin gate on every routine result (exact https origin, path prefix for shared hosts such as `swiggy.com/instamart`, payment frames only
  when the caller expects one). Look-alikes (`rn`/`m`, `1`/`l`, punycode, brand-in-host) are refused with a reason.
* Pay is split in two label classes (`FINAL_PAY_RE`, `ADVANCE_RE`) that can never both match. `click` routines refuse anything final-looking by any
  of its names (text, aria-label, title, value) or by form action. `find_pay_control` only *describes* the control; `press_pay` re-finds it and checks the
  fingerprint taken when the cart was read, so a cart or control that changed after the user's yes is not pressed. A pay form that posts to another
  origin is unusable.
* Cart reads report everything on the page (an auto-added item is a line, a late tip is a fee of kind `tip`); the adapter flags, shop-core decides.

## Live behaviour is UNVERIFIED

Selectors were written from public knowledge, not recorded from the live sites, and the fixtures are synthetic. `verified` stays `False` until someone
runs each adapter's `MANUAL_CHECKLIST` by hand (small spending limit, own account) and changes it in a separate commit. Merchants' terms on automation are
also unchecked: show the per-merchant notice.

## Changing a selector

Bump `rules_version` in the adapter. Keep selectors inside the subset in `dom.py` (the adapter constructor validates it) and regexes free of lookbehind
and named groups (JS and Python must agree). `tests/shop/merchants/test_merchants_js_parity.py` runs both engines on the same pages in headless Chromium.
