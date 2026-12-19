# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Wallet backends. External password managers are subprocess-only (never linked or bundled).

  local        built-in vault (Argon2id + XChaCha20-Poly1305), the fallback
  bitwarden    Bitwarden / Vaultwarden via `bw`
  keepassxc    KeePassXC via `keepassxc-cli` (read-only)
  onepassword  1Password via `op`

Each external adapter exposes create(settings) for wallet.service.make_backend and reads its non-secret options from
<wallet dir>/backend-<name>.json. See the module docstrings for item layouts and the [verify] notes."""
