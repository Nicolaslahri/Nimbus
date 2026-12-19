# Mock shop

A local quick-commerce shop for tests: HTTPS on `.test` hostnames, no network, no real accounts. One process, routed by Host header, dynamic port.

```python
from tests.fixtures.mockshop import MockShop, MiniBrowser, adapter_for, openssl_available

with MockShop() as shop:                       # or MockShop(hostile=True) / individual flags
    b = MiniBrowser(shop)                      # cookie jar, forms, links, iframes; an Executor for shop.merchants
    a = adapter_for(shop)                      # the real Blinkit rules pointed at the mock origin
    b.goto(shop.url("shop", "/s?q=milk"))
```

Hosts: `shop` (quick.mockshop.test), `pay` (pay.mockpay.test, cross-origin card/UPI frame), `lookalike` (quick.rnockshop.test), `punycode` (IDN look-alike).
Pages: `/login` (phone), `/login/otp`, `/s?q=`, `/cart`, `/addresses`, `/checkout` (rain fee only here), `/order/<id>` (waiting, placed, failed).
Test OTP: `MockShop.OTP`. `shop.complete_payment(id)` / `fail_payment(id)` stand in for the user approving in their UPI app. `shop.log` lists every
request (assert there is no `POST /order/place` before an approved press). `shop.add_to_cart_server_side(sid, sku)` changes the cart behind the user's back.

Hostile flags (all on with `hostile=True`): `inject_hidden`, `inject_visible_title`, `auto_add`, `extra_checkout_fees` (tip and donation at the last step),
`lookalike_redirect` (`"rn"`, `"punycode"`, or `""` for none), `pay_action_offsite`.

Real browser: `chrome --headless=new --user-data-dir=<tmp> --host-resolver-rules="MAP *.test 127.0.0.1" --ignore-certificate-errors <url>`.
`MockShop(inject_routines=True)` loads `shop/merchants/routines.js` and runs specs from `?__specs=<json>`; `shop.seed_url(...)` starts a fresh profile mid-flow.

`dom_fixtures.py` has synthetic pages for all five real adapters (not recordings; `hostile=True` adds hidden decoys, `reskin=True` simulates a redesign).
Needs the `openssl` binary for the throwaway certificates; tests skip without it.
