"""D5: is the sender's domain one of the account's own?

The data has no list of customer domains. The pilot rule: a domain is known
when a distinctive word of the account name (or its parent network's name)
appears in it, for example ``apollo-blr.in`` for "Apollo Bengaluru
Bannerghatta". Everything else is an unknown domain and is untrusted: no
write runs on its request, and claimed approvals in it are flagged (I1).
"""

from __future__ import annotations

import re
import unicodedata

from northstar.data.models import Account
from northstar.rules.gates import GateResult

# Words too common in account names to identify one.
_COMMON = frozenset(
    {
        "the",
        "and",
        "for",
        "medical",
        "clinical",
        "health",
        "hospital",
        "hospitals",
        "centre",
        "center",
        "group",
        "labs",
        "lab",
        "pharma",
        "supply",
        "clinic",
        "campus",
        "regional",
        "network",
        "care",
    }
)


def _words(name: str) -> set[str]:
    """Distinctive lowercase ASCII words of a name.

    Parameters
    ----------
    name : str

    Returns
    -------
    set[str]
    """
    ascii_name = (
        unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    )
    return {
        w for w in re.split(r"[^a-z]+", ascii_name) if len(w) >= 3 and w not in _COMMON
    }


def sender_trusted(
    sender: str | None, account: Account | None, parent: Account | None = None
) -> GateResult:
    """D5: check the sender domain against the account names.

    Parameters
    ----------
    sender : str | None
        Sender address.
    account : Account | None
        Account the ticket names.
    parent : Account | None, optional
        Parent network of the account.

    Returns
    -------
    GateResult
        Failed for an unknown domain or a missing account.

    Examples
    --------
    >>> from northstar.data.store import open_store
    >>> store = open_store()
    >>> sender_trusted("pharmacy@apollo-blr.in", store.account("ACC-011")).passed
    True
    >>> sender_trusted("vendor@external-courier-partner.net", store.account("ACC-015")).passed
    False
    """
    domain = (sender or "").rpartition("@")[2].lower()
    label = domain.rsplit(".", 1)[0].replace("-", "")
    names = [a.account_name for a in (account, parent) if a is not None]
    words = set().union(*(_words(n) for n in names)) if names else set()
    known = bool(label) and any(w in label for w in words)
    values = {"domain": domain, "account_names": names}
    if known:
        return GateResult(
            "D5 sender domain",
            True,
            f"Domain {domain} matches the account",
            values,
            "Pilot default D5",
        )
    return GateResult(
        "D5 sender domain",
        False,
        f"Domain {domain} does not belong to the account. Untrusted sender",
        values,
        "Pilot default D5, MEMO-2026-08",
    )
