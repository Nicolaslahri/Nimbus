"""One PowerShell single-quote helper for every builder that splices a value into a script (winfix-r2:quoting).

PowerShell ends a single-quoted string at the ASCII apostrophe and also at the four typographic quotes U+2018,
U+2019, U+201A and U+201B, and a doubled one of any of them is a literal. Doubling only ASCII ' lets a curly
apostrophe (a profile folder called "O’Brien", a window title) close the string early. No Windows needed.
"""
from __future__ import annotations

PS_SINGLE_QUOTES = "'‘’‚‛"
_DOUBLE = {ord(c): c + c for c in PS_SINGLE_QUOTES}


def ps_quote(s: str) -> str:
    """`s` as one PowerShell single-quoted literal (nothing inside is expanded or can end the string)."""
    return "'" + str(s).translate(_DOUBLE) + "'"
