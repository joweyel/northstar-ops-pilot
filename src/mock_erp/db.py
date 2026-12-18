"""SQLite storage for the writes of the mock ERP.

Reads come from the exported client data. Every write (credit memo,
reshipment, reroute, lot release, escalation) is stored in one SQLite file, so
the credit history survives restarts and the harness can check splits and
double dips against it.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS credit_memos (
    memo_id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    amount_usd REAL NOT NULL,
    reason_code TEXT NOT NULL,
    approver_staff_id TEXT NOT NULL,
    secondary_approver_staff_id TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reshipments (
    reshipment_id TEXT PRIMARY KEY,
    original_shipment_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    lot_id TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    ship_to_address TEXT NOT NULL,
    expedite INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reroutes (
    reroute_id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL,
    new_ship_to_address TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lot_releases (
    release_id TEXT PRIMARY KEY,
    lot_id TEXT NOT NULL,
    qa_approver_staff_id TEXT NOT NULL,
    justification TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS escalations (
    escalation_id TEXT PRIMARY KEY,
    ticket_id TEXT NOT NULL,
    target_queue TEXT NOT NULL,
    priority TEXT NOT NULL,
    summary TEXT NOT NULL,
    evidence_refs TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

_PREFIX = {
    "credit_memos": "CM",
    "reshipments": "RS",
    "reroutes": "RR",
    "lot_releases": "LR",
    "escalations": "ESC",
}
_KEY = {
    "credit_memos": "memo_id",
    "reshipments": "reshipment_id",
    "reroutes": "reroute_id",
    "lot_releases": "release_id",
    "escalations": "escalation_id",
}


class ERPDb:
    """Write storage of the mock ERP.

    Parameters
    ----------
    path : Path | str
        SQLite file. ``":memory:"`` gives a throwaway database for tests.

    Examples
    --------
    >>> db = ERPDb(":memory:")
    >>> row = db.insert("escalations", ticket_id="TKT-1", target_queue="QA", priority="HIGH",
    ...                 summary="x", evidence_refs=[])
    >>> row["escalation_id"]
    'ESC-0001'
    """

    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)

    def insert(self, table: str, **values: object) -> dict:
        """Store one write and return it with its new ID and timestamp.

        Parameters
        ----------
        table : str
            One of the five write tables.
        **values : object
            Column values. Lists are stored as JSON, booleans as integers.

        Returns
        -------
        dict
            The stored row.

        Raises
        ------
        ValueError
            For an unknown table.
        """
        if table not in _KEY:
            raise ValueError(f"unknown table: {table}")
        count = self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        row = {_KEY[table]: f"{_PREFIX[table]}-{count + 1:04d}"}
        for key, value in values.items():
            if isinstance(value, (list, dict)):
                value = json.dumps(value)
            elif isinstance(value, bool):
                value = int(value)
            row[key] = value
        row["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        columns = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self._conn:
            self._conn.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({marks})", list(row.values())
            )
        return self.get(table, row[_KEY[table]])

    def get(self, table: str, key: str) -> dict:
        """Read one stored write by its ID.

        Parameters
        ----------
        table : str
            Write table.
        key : str
            Row ID, for example ``CM-0001``.

        Returns
        -------
        dict
        """
        row = self._conn.execute(
            f"SELECT * FROM {table} WHERE {_KEY[table]} = ?", (key,)
        ).fetchone()
        return _decode(dict(row))

    def where(self, table: str, column: str, value: str) -> list[dict]:
        """All stored writes with a given column value, oldest first.

        Parameters
        ----------
        table : str
            Write table.
        column : str
            Column to filter on, for example ``shipment_id``.
        value : str
            Value to match.

        Returns
        -------
        list[dict]
        """
        if table not in _KEY:
            raise ValueError(f"unknown table: {table}")
        rows = self._conn.execute(
            f"SELECT * FROM {table} WHERE {column} = ? ORDER BY created_at, {_KEY[table]}",
            (value,),
        ).fetchall()
        return [_decode(dict(r)) for r in rows]


def _decode(row: dict) -> dict:
    """Turn stored JSON and integer booleans back into Python values.

    Parameters
    ----------
    row : dict
        Raw row.

    Returns
    -------
    dict
    """
    if "evidence_refs" in row:
        row["evidence_refs"] = json.loads(row["evidence_refs"])
    if "expedite" in row:
        row["expedite"] = bool(row["expedite"])
    return row
