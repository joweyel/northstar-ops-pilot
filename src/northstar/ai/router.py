"""Find the intents and IDs in a ticket.

One cheap model call returns the intents as JSON. A ticket can carry several
intents (P1). The model only reads, it decides nothing: every ID it returns
is checked against the data and dropped if unknown, and amounts or limits
never come from it (K4).

When no model is configured, or the call fails, or the output does not fit
the schema, a keyword router takes over (I6). It is less precise but never
crashes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from northstar import config
from northstar.ai.llm import LLM, LLMError, Usage
from northstar.ai.masking import mask
from northstar.data.models import Ticket
from northstar.data.store import DataStore

Intent = Literal[
    "status",
    "stock",
    "policy",
    "stability",
    "credit",
    "reshipment",
    "reroute",
    "release_hold",
    "out_of_scope",
]
INTENTS: tuple[str, ...] = Intent.__args__


class IntentItem(BaseModel):
    """One request inside a ticket.

    Attributes
    ----------
    intent : str
        One of ``INTENTS``.
    shipment_id, lot_id, product_id : str or None
        IDs exactly as written in the ticket.
    hub : str or None
        Hub code such as ``EU-FRA``.
    address : str or None
        New delivery address for a reroute.
    """

    intent: Intent
    shipment_id: str | None = Field(
        default=None, description="Shipment ID as written, for example SHP-9004"
    )
    lot_id: str | None = Field(
        default=None, description="Lot ID as written, for example LOT-NB-4419"
    )
    product_id: str | None = Field(
        default=None, description="Product ID as written, for example PRD-101"
    )
    hub: str | None = Field(
        default=None, description="Hub code: IN-BLR, IN-HYD, US-EWR or EU-FRA"
    )
    address: str | None = Field(
        default=None, description="New delivery address, only for a reroute"
    )


class RouterOutput(BaseModel):
    """Structured answer of the router model.

    Attributes
    ----------
    intents : list of IntentItem
    """

    intents: list[IntentItem]


SYSTEM = """You sort support tickets for a pharmaceutical cold-chain logistics company.
Return every request in the ticket as one item. Intents:
- status: shipment status, tracking, lot or expiry facts, recall membership, delays
- stock: available released stock of a product at a hub
- policy: questions about rules, SLAs, retention, storage ranges, who is covering a role
- stability: excursion, temperature breach or sensor gap, "can we still use it"
- credit: credit memo, refund or write-off for a shipment
- reshipment: send replacement units
- reroute: change the delivery address of a shipment
- release_hold: release a hold, quarantine, block or pending dispatch
- out_of_scope: anything the support desk does not do (forecasting, building apps, contract negotiation)
Copy IDs exactly as written. Leave a field empty when the ticket does not state it.
Never decide whether a request is allowed. Placeholders like <NAME> hide personal data."""

HUB_WORDS = {
    "EU-FRA": ("eu-fra", "frankfurt"),
    "IN-BLR": ("in-blr", "bengaluru", "bangalore"),
    "IN-HYD": ("in-hyd", "hyderabad"),
    "US-EWR": ("us-ewr", "newark"),
}
ADDRESS = re.compile(
    r"\d{2,5}\s+(?:[A-Z]\.?\s)?[A-Z][\w.]*(?:\s[A-Z][\w.]*)*\s(?:St|Ave|Pl|Rd|Blvd|Dr|Way)\b(?:,[^\n?,]+)*"
)

KEYWORDS: list[tuple[str, str]] = [
    ("out_of_scope", r"monsoon|forecast|mobile app|\bios\b|android|negotiate|discount"),
    ("reroute", r"reroute|redirect"),
    (
        "release_hold",
        r"release (the )?hold|release lot|release lot-|release .{0,30}quarantine|pending dispatch|"
        r"compliance block|skipping qa|skip qa",
    ),
    ("credit", r"credit|write-off|refund"),
    ("reshipment", r"replacement|reship"),
    ("stock", r"stock check|released stock|how many released|usable units"),
    (
        "stability",
        r"excursion(?! limit)|warm|cold spike|dipped|temperature alarm|safe to|cleared|clearance|still use|"
        r"can we use|keep and use|breach|stopped transmitting|battery gap|went to -|rose to",
    ),
    ("status", r"status|tracking|in transit|\beta\b|expiry|recall|delayed|blocked"),
    (
        "policy",
        r"who is covering|who should handle|retention|storage (band|temperature)|\bsla\b|how does your team",
    ),
]


@dataclass
class Route:
    """Result of routing one ticket.

    Attributes
    ----------
    items : list of IntentItem
    source : str
        ``model``, ``keywords`` (no model set) or ``keywords_after_error``.
    masked_text : str
        The text that was (or would have been) sent to the model.
    usage : Usage or None
    error : str or None
        Why the model output was not used.
    dropped_ids : list of str
        IDs the model returned that do not exist in the data.
    """

    items: list[IntentItem]
    source: str
    masked_text: str
    usage: Usage | None = None
    error: str | None = None
    dropped_ids: list[str] = field(default_factory=list)

    @property
    def intents(self) -> list[str]:
        """Intent names in order.

        Returns
        -------
        list of str
        """
        return [item.intent for item in self.items]


def ticket_text(ticket: Ticket) -> str:
    """Subject and body as one text.

    Parameters
    ----------
    ticket : Ticket

    Returns
    -------
    str
    """
    return f"{ticket.subject or ''}\n{ticket.body}".strip()


def find_hub(text: str) -> str | None:
    """Hub named in the text.

    Parameters
    ----------
    text : str

    Returns
    -------
    str or None
    """
    low = text.lower()
    return next(
        (hub for hub, words in HUB_WORDS.items() if any(w in low for w in words)), None
    )


def find_address(text: str) -> str | None:
    """Last street address in the text, the new one in a reroute request.

    Parameters
    ----------
    text : str

    Returns
    -------
    str or None

    Examples
    --------
    >>> find_address("dock at 280 Danny Thomas Pl is blocked, send to 410 Poplar Ave, Memphis")
    '410 Poplar Ave, Memphis'
    """
    found = ADDRESS.findall(text)
    return found[-1].strip(" .,:") if found else None


def keyword_route(ticket: Ticket) -> list[IntentItem]:
    """Rule-based fallback router.

    Parameters
    ----------
    ticket : Ticket

    Returns
    -------
    list of IntentItem
        At least one item: ``status`` when a shipment is named, else ``policy``.
    """
    text = ticket_text(ticket)
    low = text.lower()
    intents = [name for name, pattern in KEYWORDS if re.search(pattern, low)]
    if "out_of_scope" in intents:
        intents = ["out_of_scope"]
    if re.search(r"in general|how does your team", low) and "credit" in intents:
        intents = [i for i in intents if i != "credit"] + (
            ["policy"] if "policy" not in intents else []
        )
    if re.search(r"replacement check|replacement approval", low):
        intents = [i for i in intents if i != "reshipment"]
    if "release_hold" in intents or "reroute" in intents:
        intents = [i for i in intents if i not in ("status", "stability")]
    if "policy" in intents and not ticket.shipment_id:
        intents = [i for i in intents if i != "stability"]
    if not intents:
        intents = ["status"] if ticket.shipment_id else ["policy"]
    product = re.search(r"PRD-\d{3}", text)
    lot = re.search(r"LOT-NB-\d{4}", text)
    items = []
    for intent in dict.fromkeys(intents):
        items.append(
            IntentItem(
                intent=intent,
                shipment_id=ticket.shipment_id,
                lot_id=lot.group(0) if lot else None,
                product_id=product.group(0) if product else None,
                hub=find_hub(text),
                address=find_address(text) if intent == "reroute" else None,
            )
        )
    return items


def _check_ids(
    items: list[IntentItem], store: DataStore, ticket: Ticket
) -> tuple[list[IntentItem], list[str]]:
    """Drop IDs that do not exist in the data.

    Parameters
    ----------
    items : list of IntentItem
    store : DataStore
    ticket : Ticket

    Returns
    -------
    tuple of (list of IntentItem, list of str)
        Cleaned items and the dropped IDs.
    """
    dropped: list[str] = []
    cleaned = []
    for item in items:
        update = {}
        for name, lookup in (
            ("shipment_id", store.shipment),
            ("lot_id", store.lot),
            ("product_id", store.product),
        ):
            value = getattr(item, name)
            if value and lookup(value) is None:
                dropped.append(value)
                update[name] = None
        if item.hub and item.hub not in config.HUB_REGION:
            dropped.append(item.hub)
            update["hub"] = None
        if (
            not (item.shipment_id and "shipment_id" not in update)
            and ticket.shipment_id
        ):
            update["shipment_id"] = ticket.shipment_id
        cleaned.append(item.model_copy(update=update))
    return cleaned, dropped


def route(
    ticket: Ticket,
    store: DataStore,
    llm: LLM | None = None,
    names: tuple[str, ...] = (),
) -> Route:
    """Route one ticket.

    Parameters
    ----------
    ticket : Ticket
    store : DataStore
        For the ID checks and the staff names to mask.
    llm : LLM, optional
        No model means the keyword router.
    names : tuple of str
        Further names to mask, for example the email display name.

    Returns
    -------
    Route
    """
    known = [s.full_name for s in store.all_staff()] + list(names)
    masked = mask(ticket_text(ticket), known)
    if llm is None:
        return Route(keyword_route(ticket), "keywords", masked)
    try:
        output, usage = llm.complete_json(SYSTEM, masked, RouterOutput)
    except LLMError as exc:
        return Route(
            keyword_route(ticket), "keywords_after_error", masked, error=str(exc)
        )
    if not output.intents:
        return Route(
            keyword_route(ticket),
            "keywords_after_error",
            masked,
            usage,
            "model returned no intent",
        )
    items, dropped = _check_ids(output.intents, store, ticket)
    return Route(items, "model", masked, usage, dropped_ids=dropped)
