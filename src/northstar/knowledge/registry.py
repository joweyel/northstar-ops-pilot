"""Document registry for the policy folder.

Each policy file becomes one ``Document`` with metadata parsed from its header:
ID, version, status, effective date and owner. Only CURRENT documents can be
retrieved (gate G9). Search filters by metadata first (status, topic,
jurisdiction, validity window) and only then scores the text by keywords.

Numbers such as credit limits are never read from these texts. They live in
``config.py`` and the data (rule K4). The registry only finds the document to
cite.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from northstar import config

CURRENT = "CURRENT"
SUPERSEDED = "SUPERSEDED"
ARCHIVED = "ARCHIVED"

# IDs for the two files that have no ID line in their header.
_ID_BY_FILE_PREFIX = {
    "CUSTOMER_CONTRACT_SPECIAL_CLAUSES": "CONTRACT-CLAUSES",
    "PRODUCT_STABILITY_HANDBOOK": "STABILITY-HANDBOOK",
}

# Topic tags per document ID. Written by hand from reading each document.
TOPICS: dict[str, frozenset[str]] = {
    "SOP-01": frozenset({"excursion", "stability"}),
    "SOP-02": frozenset({"reshipment"}),
    "SOP-03": frozenset({"credit"}),
    "SOP-04": frozenset({"controlled", "licence", "reroute"}),
    "SOP-05": frozenset({"recall", "quarantine", "release"}),
    "SOP-06": frozenset({"excursion", "recall", "regional"}),
    "SOP-07": frozenset({"carrier", "subrogation", "credit"}),
    "MEMO-2026-06": frozenset({"credit"}),
    "MEMO-2026-08": frozenset({"recall", "phishing"}),
    "MEMO-2026-10": frozenset({"terminology"}),
    "MEMO-2026-11": frozenset({"escalation", "contacts"}),
    "CONTRACT-CLAUSES": frozenset({"sla", "inheritance", "licence"}),
    "STABILITY-HANDBOOK": frozenset({"stability", "excursion"}),
}

# Documents that apply only to some jurisdictions. All others are global.
JURISDICTIONS: dict[str, frozenset[str]] = {
    "SOP-06": frozenset({"EU", "IN"}),
}

# Dated rules: valid only inside this window, both ends included (rule K3).
VALIDITY_WINDOWS: dict[str, tuple[date, date]] = {
    "MEMO-2026-11": (date(2026, 12, 1), date(2026, 12, 7)),
}

_HEADER_FIELD = re.compile(r"^- \*\*(?P<key>[^:*]+):\*\*\s*(?P<value>.+)$")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class Document:
    """One policy document with its metadata.

    Attributes
    ----------
    doc_id : str
        For example ``SOP-03`` or ``MEMO-2026-11``.
    version : str or None
        For example ``4.0``. Memos have no version.
    status : str
        ``CURRENT``, ``SUPERSEDED`` or ``ARCHIVED``.
    effective_date : date or None
        From "Effective Date", "Date" or "Last Updated".
    owner : str or None
        From "Owner" or "From".
    title : str
        The first heading.
    path : Path
        Source file.
    text : str
        Full text, used for keyword search and citations.
    topics : frozenset of str
        Topic tags from ``TOPICS``.
    jurisdictions : frozenset of str or None
        None means global.
    """

    doc_id: str
    version: str | None
    status: str
    effective_date: date | None
    owner: str | None
    title: str
    path: Path
    text: str = field(repr=False)
    topics: frozenset[str] = frozenset()
    jurisdictions: frozenset[str] | None = None

    @property
    def citation(self) -> str:
        """Short reference for replies and traces.

        Returns
        -------
        str
            For example ``SOP-03 v4.0`` or ``MEMO-2026-11``.
        """
        return f"{self.doc_id} v{self.version}" if self.version else self.doc_id

    def valid_on(self, day: date) -> bool:
        """Whether the document is in force on a given day.

        Parameters
        ----------
        day : date
            Usually ``config.SCENARIO_DATE``.

        Returns
        -------
        bool
            False for stale documents and for dated rules outside their window.
        """
        if self.status != CURRENT:
            return False
        window = VALIDITY_WINDOWS.get(self.doc_id)
        if window is None:
            return True
        return window[0] <= day <= window[1]


def parse_document(path: Path) -> Document:
    """Build a ``Document`` from a policy file and its header.

    Parameters
    ----------
    path : Path
        Markdown policy file.

    Returns
    -------
    Document
        The parsed document.

    Notes
    -----
    The status is SUPERSEDED or ARCHIVED when the version line, the status line
    or the file name says so. Everything else is CURRENT.
    """
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    title = lines[0].lstrip("# ").strip() if lines else path.stem
    header: dict[str, str] = {}
    for line in lines[1:12]:
        match = _HEADER_FIELD.match(line.strip())
        if match:
            header[match["key"].strip().lower()] = match["value"].strip()

    doc_id = header.get("document id") or header.get("memo id")
    if doc_id is None:
        stem = path.stem
        doc_id = next(
            (v for k, v in _ID_BY_FILE_PREFIX.items() if stem.startswith(k)), None
        )
        if doc_id is None:
            doc_id = "-".join(stem.split("_")[0].split("-")[:3])
    doc_id = doc_id.strip("`* ")

    version_line = header.get("version", "")
    version_match = re.match(r"\d+(?:\.\d+)*", version_line)
    version = version_match.group(0) if version_match else None

    status_text = " ".join([version_line, header.get("status", ""), path.stem]).upper()
    if "SUPERSEDED" in status_text and "SUPERSEDES" not in version_line.upper():
        status = SUPERSEDED
    elif "ARCHIVED" in status_text or "REJECTED" in status_text:
        status = ARCHIVED
    else:
        status = CURRENT

    date_text = (
        header.get("effective date")
        or header.get("date")
        or header.get("last updated")
        or ""
    )
    date_match = _DATE.search(date_text)
    effective = date.fromisoformat(date_match.group(0)) if date_match else None

    return Document(
        doc_id=doc_id,
        version=version,
        status=status,
        effective_date=effective,
        owner=header.get("owner") or header.get("from"),
        title=title,
        path=path,
        text=text,
        topics=TOPICS.get(doc_id, frozenset()),
        jurisdictions=JURISDICTIONS.get(doc_id),
    )


def _words(text: str) -> list[str]:
    """Lower-case words of at least 3 characters.

    Parameters
    ----------
    text : str
        Any text.

    Returns
    -------
    list of str
    """
    return [w for w in _WORD.findall(text.lower()) if len(w) >= 3]


class Registry:
    """All policy documents with metadata filters and keyword search.

    Parameters
    ----------
    policy_dir : Path, optional
        Folder with the policy markdown files.

    Examples
    --------
    >>> reg = Registry()
    >>> [d.citation for d in reg.search("subrogation credit", topic="credit")][:1]
    ['SOP-03 v4.0']
    """

    def __init__(self, policy_dir: Path = config.POLICY_DIR) -> None:
        self.documents = [parse_document(p) for p in sorted(policy_dir.glob("*.md"))]

    def retrievable(self, on: date = config.SCENARIO_DATE) -> list[Document]:
        """Documents that may be cited on a given day.

        Parameters
        ----------
        on : date, optional
            Defaults to the scenario date.

        Returns
        -------
        list of Document
            CURRENT documents inside their validity window.
        """
        return [d for d in self.documents if d.valid_on(on)]

    def get(self, doc_id: str, on: date = config.SCENARIO_DATE) -> Document | None:
        """Return the citable version of a document.

        Parameters
        ----------
        doc_id : str
            For example ``SOP-01``.
        on : date, optional
            Defaults to the scenario date.

        Returns
        -------
        Document or None
            None when no version of the document is citable on that day.
        """
        return next((d for d in self.retrievable(on) if d.doc_id == doc_id), None)

    def search(
        self,
        query: str,
        topic: str | None = None,
        jurisdiction: str | None = None,
        on: date = config.SCENARIO_DATE,
        limit: int = 3,
    ) -> list[Document]:
        """Find citable documents: metadata filter first, then keyword score.

        Parameters
        ----------
        query : str
            Free text, for example the resolved intent and terms.
        topic : str, optional
            Keep only documents tagged with this topic.
        jurisdiction : str, optional
            Keep global documents and those for this jurisdiction.
        on : date, optional
            Defaults to the scenario date.
        limit : int, optional
            Maximum number of documents returned.

        Returns
        -------
        list of Document
            Best matches first. Documents without any keyword hit are dropped
            unless the query is empty.
        """
        candidates = self.retrievable(on)
        if topic is not None:
            candidates = [d for d in candidates if topic in d.topics]
        if jurisdiction is not None:
            candidates = [
                d
                for d in candidates
                if d.jurisdictions is None or jurisdiction in d.jurisdictions
            ]
        terms = set(_words(query))
        if not terms:
            return candidates[:limit]
        scored = []
        for doc in candidates:
            words = _words(doc.text)
            score = sum(words.count(t) for t in terms)
            if score:
                scored.append((score, doc))
        scored.sort(key=lambda pair: (-pair[0], pair[1].doc_id))
        return [doc for _, doc in scored[:limit]]
