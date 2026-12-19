# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Ordering: the deterministic core that sits between the model and a shop.

The model proposes (an intent, a product pick). Code decides: the cart is read by extension code, diffed against
the frozen intent, checked against policy, shown on a confirmation card, and Pay is only reachable with a
single-use token minted from a local "yes". Nothing here imports the heavy submodules, so a missing optional part
(merchant adapters, handoff UI) never breaks `import shop`."""
