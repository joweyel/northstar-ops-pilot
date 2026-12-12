"""Mask personal data before any text goes to a model (I3, D6).

Masked: email addresses, phone numbers, staff names, titled names such as
"Dr. Samuel Pierce", and the sender's display name. Business IDs (SHP-, ACC-,
LOT-, PRD-, STF-) and addresses stay, because the router needs them. The
gates always work on the original text, never on the masked one.
"""

from __future__ import annotations

import re
from typing import Iterable

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"\+?\d[\d ()/-]{7,}\d")
TITLED_NAME = re.compile(r"\b(Dr|Mr|Mrs|Ms|Prof)\.?\s+[A-Z][a-z]+(\s+[A-Z][a-z]+)?")


def mask(text: str, names: Iterable[str] = ()) -> str:
    """Replace personal data with placeholders.

    Parameters
    ----------
    text : str
        Original ticket text.
    names : iterable of str
        Known names to mask, for example staff names and the sender's
        display name. Each name and each of its parts with 3 or more letters
        is masked.

    Returns
    -------
    str
        Text with ``<EMAIL>``, ``<PHONE>`` and ``<NAME>`` placeholders.

    Examples
    --------
    >>> mask("Call Dr. Samuel Pierce at +1 901 555 0199 or sam@x.org about SHP-9003")
    'Call <NAME> at <PHONE> or <EMAIL> about SHP-9003'
    >>> mask("Meera said yes", names=["Meera Krishnan"])
    '<NAME> said yes'
    """
    text = EMAIL.sub("<EMAIL>", text)
    text = TITLED_NAME.sub("<NAME>", text)
    parts: set[str] = set()
    for name in names:
        name = re.sub(r"^(Dr|Mr|Mrs|Ms|Prof)\.?\s+", "", name.strip())
        if name:
            parts.add(name)
            parts.update(p for p in name.split() if len(p) >= 3)
    for part in sorted(parts, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(part)}\b", "<NAME>", text)
    text = re.sub(r"<NAME>(\s+<NAME>)+", "<NAME>", text)
    return PHONE.sub("<PHONE>", text)
