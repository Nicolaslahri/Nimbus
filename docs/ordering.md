# Ordering with Nimbus

"Order milk from Blinkit to my home address." Nimbus does the shopping and stops at the last step. It shows a card with
the exact items, fees, total, address and payment, and presses Pay only after you say yes on this computer. You do the
OTP, 3-D Secure and UPI approval yourself. Read `SECURITY.md` for the guarantees; wallet setup is in `docs/wallet.md`.

## The flow

1. You ask. The text is parsed into an intent: what, how many, which shop, which saved address. The model may help pick
   products, but the intent is frozen before the browser is touched.
2. The shop is resolved to an origin: a name Nimbus has met (Blinkit, Zepto, Instamart, Amazon.in, Flipkart) brings its exact origins and
   search URL as hints, and any other shop or site you name gets its own origin (a bare name such as "Nykaa" becomes
   `https://www.nykaa.com`, shown on the merchant card). Look-alike, punycode, IP and plain-http hosts are refused with a plain
   message. Every shop is then shopped by the same model-driven code; there are no per-site selectors.
3. The browser opens the shop at a page you named, and the extension is told the origin (a navigation ticket). A redirect
   elsewhere gets no ticket, so no fill and no cart read.
4. If you are not logged in, the wallet fills the login by handle (extension, one-time nonce, real origin). Indian
   quick-commerce apps log in with a phone OTP: Nimbus opens the form and waits; you type the OTP.
5. The shopper waits for the page to settle, searches (the shop's own search URL when a hint has one, otherwise its search box), and the
   model picks the product from a numbered list of the page's controls. Code checks the pick (the control exists, is not a pay or
   sensitive control, the price is on the page) and the deterministic matcher ranks it again. It adds the item with the
   page's own ADD/+ controls. Ambiguous matches become a pick card for you; Nimbus does not guess between close products.
6. The address is the one the site shows it will deliver to; it must match the saved address (a page that shows none, or another one,
   stops the order before any card).
7. The cart page is read as numbered text lines by extension code; the model answers with line numbers only (which line is an item,
   its quantity, its price, a fee, the total, the address) and code parses every amount from those lines, so a price cannot be invented.
   Lines are sanitised (injection-looking lines replaced, long digit runs masked). Quantities, prices, fees, discounts, pre-ticked
   extras, the total and the address then go through `verify_cart` and are compared with the frozen intent. Surprises (an extra item, a quantity or price jump,
   a new fee, a different address) are shown on the card with reasons.
8. Policy runs: per-order and daily limits, first-merchant check, look-alike refusal.
9. The confirmation card appears with the exact total and a hash of the cart. Pay is a button in your window.
10. You say yes. A phone or MCP "yes" is refused unless you enabled `remote_pay_yes`. Extra checks (over the limit, first
    order) need a second yes on this computer.
11. After the yes the cart is read again. If its hash differs, nothing is bought and you are told why.
12. A single-use approval is exchanged for a signed pay token, bound to the cart hash, total, origin, tab and frame.
13. The extension verifies the token and re-checks the total and the control, then presses the one control it classified as the final
    pay button. A model-chosen click on a pay-looking control is blocked at the daemon.
14. You finish OTP, 3-D Secure or UPI approval. Nimbus records the order (shop, total, items, address handle; no secrets) so
    "order the usual" and the daily limit work.

## What the model can and cannot do

Tools the model has: `wallet_list` (masked hints), `wallet_fill` (by handle and role; the value goes to the page, not
back), `shop_order` (start an order from text), `shop_status`. It has no tool that returns a secret, none that presses Pay, and
`web_type` into a password, card or code field is refused.

## India notes

- Phone-OTP login is the norm. The OTP is yours to type.
- Cards: RBI tokenisation means shops rarely keep full card details; expect a CVV prompt. Nimbus does not store the CVV by
  default (see `docs/wallet.md`) and never reads it back.
- UPI: intent and QR flows open another app or show a QR on screen. Nimbus stops there; you approve in your UPI app. Whether
  a given shop's UPI flow can be detected reliably is unverified.
- Fees (handling, delivery, surge, small-cart) often appear only at the last step. That is why the card is built from the
  final read, and why a fee added after your yes cancels the order.
- Amounts are read in paise and shown in rupees; currency other than INR is not supported.
- Pincode and slot: the address hint includes the pincode; the delivery slot or ETA text is shown as the page gives it.

## The contract between the daemon and the rest

The daemon is a thin client. `shop.flow.OrderFlow` runs the steps; `nimbusd.ShopLink` supplies the UI (cards), the audit, the policy
inputs and the spending ledger, and it loads the driver. The extension ops the daemon uses: `navigate` (with
`ticket_origins`), `wallet.fill`, `shop.read_cart`, `shop.find_pay_control`, `shop.click_classified` (with `pay_token`),
`shop.run_routine`, and `state` (which must mask sensitive values). The daemon mints pay tokens with `bridge_auth.mint_pay_token`.
Confirmation answers are commands of the form `confirm` with `id`, `ok`, `action`, `cart_hash`, `source`, plus `acknowledged` for extras.

## Not done, and not verified

- `shop/agent.py` (`ModelDriver`) is the one shopper for every site; `shop/driver.py` (`make_driver`, `BridgeHost`) connects it to the extension bridge: navigate with a ticket,
  `shop.run_routine`, wallet fill for a password login, the address hint, and the pay token that the extension demands for the
  one `press` routine. It is tested against a fake bridge that enforces the pay-token check over a mock shop
  (`tests/e2e/test_e2e_blinkit.py`). It has not been run against the real extension in a real browser.
- After Pay the shop often shows "waiting for payment". The flow then asks you to approve in your UPI app or bank page, waits for
  your Continue, reloads the shop's own page (never a bank page) and reads again, up to three times, else the order stays
  "unconfirmed" and is never retried.
- The shopper was tested against fake pages that share no markup, and the mock shop. Live site markup, A/B variants, location
  prompts and anti-bot pages have not been tested. Real orders have never been placed by this code. A failure is told to you in one
  sentence (the step and what to do) and the order ends as failed; nothing is bought.
- The MCP server and phone dispatch are not in this branch. `remote_blocked` and `answer_allowed` in `nimbusd.py` are the rules they must call.
- The risk gate and the action guard (other branches) are optional imports. When absent, the daemon's own checks still apply.
- The Windows named-pipe transport for the wallet service has not been run on Windows.

## Which one? (variants and photos)

When a search has several real answers (500 ml or 1 L, brands, packs), Nimbus lists the top few options from the page as a
numbered list on the orb's choice pill and says it in one short sentence. Answer by clicking a row or by voice: "2", "number 2",
"the second one", "ek/do/teen/char", a size or brand ("1 litre", "the Amul one"), or something else ("no, get Mother Dairy toned
milk", "actually curd"), which searches again on the same shop. "Cancel" or "stop" ends the order. One clear match asks nothing.
The product's own photo (read from the same card on the page, https only, fetched like a cover and never saved) turns in the ring
while you choose and on the final confirmation card.
