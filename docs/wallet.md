# The Nimbus wallet

The wallet keeps passwords, cards, UPI IDs and addresses so Nimbus can fill them in a web page for you, without the AI
model ever seeing them. Read `SECURITY.md` first for the guarantees and limits.

## What you can store

Items are typed: login (username, password, optional TOTP seed), card (number, expiry, name, optional CVV), UPI ID,
address, note. The model sees only a handle such as `login:amazon` or `addr:home` and a masked hint such as
"Visa ending 4242" or "Home, 560001". It can ask to fill a role (password, cc-number, address-line1 ...) by handle; it
cannot read the value, and there is no tool for that.

## Backends

Pick one in the wallet settings (`backend`):

| Backend | Where secrets live | Notes |
| --- | --- | --- |
| `local` | An encrypted vault file in the Nimbus config folder. Argon2id key from your master password, authenticated encryption wrapping a random data key. | Default. Needs `argon2-cffi` and `pynacl`. |
| `bitwarden` | Your Bitwarden or Vaultwarden vault, through its `bw` command line tool. | Nimbus never bundles `bw`. You unlock it; Nimbus talks to the CLI and holds nothing longer than a fill. |
| `keepassxc` | A KeePassXC database through `keepassxc-cli`. | Same model: external tool, user unlocks. |
| `onepassword` | 1Password through the `op` CLI. | Same model. |

The external managers are run as subprocesses; their CLIs are never installed or bundled by Nimbus. Tests use fake backends
and never contact a real vault.

## Setup

1. Install the dependencies (`pip install -r wallet/requirements.txt`; the installer does this on desktop installs).
2. Install the native messaging host and the extension (`wallet/host/install.py` registers the host for your browsers).
   Load the Nimbus Hands extension.
3. Ask for the pairing code in the Nimbus bar (`bridge_pair`) and type it in the extension's Options page. Then turn on "Wallet" there (Chrome asks for the optional native messaging permission).
4. Create the vault (master password) and add items in the wallet window. Bind each login or card to the origin it is
   for; a fill is refused anywhere else.

## Lock and unlock

The wallet locks after `autolock_s` seconds idle (default 300; there is no "never"), and on `lock`. Locking wipes the keys
from memory. The daemon cannot unlock; only the wallet window can.

`unlock_mode: os` unlocks with the OS keychain instead of a password. That is convenient and weaker: any program
running as your user can unlock it. It is off by default.

## Cards and CVV

The CVV is not stored unless you turn on `store_cvv`, and then it is labelled as stored. Under Indian rules (RBI card
tokenisation) merchants usually do not keep your card, so a repeat order often asks for the CVV again. When it does,
Nimbus asks you to type it yourself in the page. It does not read it back.

## Limits and approvals

`per_order_limit` (default 1000 rupees) and `per_day_limit` (default 3000) are checked before any card is shown. Over
the per-order limit needs a second confirmation. Over the daily limit is refused outright. `merchant_allowlist` lists
shops you trust; a shop not on it, or the first order from a shop, needs an extra confirmation. `remote_pay_yes` (off)
would let a phone say yes to the Pay card (the extra confirmations above still need this computer); leave it off unless you understand it removes the "on this computer" guarantee.

## Forgetting everything

`forget_all` wipes the vault, the pinned extension and the pairing token. It needs the exact text `FORGET ALL` and is
only available from the wallet window, not from the daemon, MCP or the phone.

## Residual risks

- Malware as your user can read the wallet role tokens and the bridge token, and can capture your master password.
- A secret that is no longer in a live buffer cannot be recognized by value by the redactor.
- Weaker modes (OS keychain unlock) trade safety for convenience.
- A fill relies on the extension's field choice. A page that hides or relabels fields can cause a refusal (safe) but not a fill
  into the wrong origin.
- An external manager's CLI is as safe as that CLI and its session.
