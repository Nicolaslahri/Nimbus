# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Nimbus wallet: handles, backends, the wallet service, redaction and audit.

Secrets live only inside the wallet service and travel only wallet service -> Native Messaging host -> extension.
The model and everything that logs or emits sees opaque handles ("card:hdfc-visa") and masked hints ("Visa ••4242").
"""
__all__ = ["models", "redact", "events", "audit", "config", "keystore", "lock", "service", "backends"]
