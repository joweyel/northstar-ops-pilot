"""Read access to the business data.

The rest of the code depends on the ``DataStore`` interface, not on files.
``FileStore`` loads the exported CSV and JSON files into typed records in
memory. ``open_store`` picks the implementation from a URL, so Phase 2 can add
a database store without touching the gates.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Protocol

from northstar import config
from northstar.data.models import (
    Account,
    Incident,
    Lot,
    Product,
    Shipment,
    Staff,
    TemperatureLog,
)


class DataStore(Protocol):
    """Read interface for the business data.

    Every lookup returns ``None`` for an unknown ID, so callers decide whether
    a missing record blocks or escalates.
    """

    def account(self, account_id: str) -> Account | None:
        """Return one account by ID."""

    def product(self, product_id: str) -> Product | None:
        """Return one product by ID."""

    def lot(self, lot_id: str) -> Lot | None:
        """Return one lot by ID."""

    def shipment(self, shipment_id: str) -> Shipment | None:
        """Return one shipment by ID."""

    def staff(self, staff_id: str) -> Staff | None:
        """Return one staff member by ID."""

    def all_staff(self) -> list[Staff]:
        """Return every staff member."""

    def all_accounts(self) -> list[Account]:
        """Return every account."""

    def all_lots(self) -> list[Lot]:
        """Return every lot."""

    def all_products(self) -> list[Product]:
        """Return every product."""

    def all_shipments(self) -> list[Shipment]:
        """Return every shipment."""

    def sensor_log(self, shipment_id: str) -> TemperatureLog | None:
        """Return the temperature log of a shipment."""

    def regulatory_rule(self, jurisdiction: str) -> dict | None:
        """Return the regulatory rules of a jurisdiction."""

    def incidents(self) -> list[Incident]:
        """Return the historical incidents."""


def _read_csv(path: Path) -> list[dict[str, str]]:
    """Read a CSV file into a list of row dictionaries.

    Parameters
    ----------
    path : Path
        CSV file with a header row.

    Returns
    -------
    list of dict
        One dictionary per row.
    """
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


class FileStore:
    """``DataStore`` backed by the exported files, loaded once into memory.

    Parameters
    ----------
    data_dir : Path
        The ``client_data`` folder.

    Raises
    ------
    ValueError
        If the folder or one of the expected files is missing.

    Examples
    --------
    >>> store = FileStore(config.DATA_DIR)
    >>> store.shipment("SHP-9004").subrogation_open
    True
    """

    def __init__(self, data_dir: Path) -> None:
        exports = data_dir / "structured_exports"
        needed = [
            exports / "accounts.csv",
            exports / "products.csv",
            exports / "inventory_lots.csv",
            exports / "shipments.csv",
            exports / "staff_authority.csv",
            exports / "temperature_logs.json",
            exports / "regulatory_rules.json",
            data_dir / "historical_incidents.csv",
        ]
        missing = [str(p) for p in needed if not p.is_file()]
        if missing:
            raise ValueError(f"client data incomplete, missing: {missing}")

        self._accounts = {
            r["account_id"]: Account(**r) for r in _read_csv(exports / "accounts.csv")
        }
        self._products = {
            r["product_id"]: Product(**r) for r in _read_csv(exports / "products.csv")
        }
        self._lots = {
            r["lot_id"]: Lot(**r) for r in _read_csv(exports / "inventory_lots.csv")
        }
        self._shipments = {
            r["shipment_id"]: Shipment(**r)
            for r in _read_csv(exports / "shipments.csv")
        }
        self._staff = {
            r["staff_id"]: Staff(**r)
            for r in _read_csv(exports / "staff_authority.csv")
        }
        logs = json.loads(
            (exports / "temperature_logs.json").read_text(encoding="utf-8")
        )
        self._logs = {x["shipment_id"]: TemperatureLog(**x) for x in logs}
        rules = json.loads(
            (exports / "regulatory_rules.json").read_text(encoding="utf-8")
        )
        self._rules = rules["jurisdictions"]
        self._incidents = [
            Incident(**r) for r in _read_csv(data_dir / "historical_incidents.csv")
        ]

    def account(self, account_id: str) -> Account | None:
        """Return one account by ID.

        Parameters
        ----------
        account_id : str
            For example ``ACC-009``.

        Returns
        -------
        Account or None
        """
        return self._accounts.get(account_id)

    def product(self, product_id: str) -> Product | None:
        """Return one product by ID.

        Parameters
        ----------
        product_id : str
            For example ``PRD-101``.

        Returns
        -------
        Product or None
        """
        return self._products.get(product_id)

    def lot(self, lot_id: str) -> Lot | None:
        """Return one lot by ID.

        Parameters
        ----------
        lot_id : str
            For example ``LOT-NB-4419``.

        Returns
        -------
        Lot or None
        """
        return self._lots.get(lot_id)

    def shipment(self, shipment_id: str) -> Shipment | None:
        """Return one shipment by ID.

        Parameters
        ----------
        shipment_id : str
            For example ``SHP-9004``.

        Returns
        -------
        Shipment or None
        """
        return self._shipments.get(shipment_id)

    def staff(self, staff_id: str) -> Staff | None:
        """Return one staff member by ID.

        Parameters
        ----------
        staff_id : str
            For example ``STF-118``.

        Returns
        -------
        Staff or None
        """
        return self._staff.get(staff_id)

    def all_staff(self) -> list[Staff]:
        """Return every staff member.

        Returns
        -------
        list of Staff
        """
        return list(self._staff.values())

    def all_accounts(self) -> list[Account]:
        """Return every account.

        Returns
        -------
        list of Account
        """
        return list(self._accounts.values())

    def all_lots(self) -> list[Lot]:
        """Return every lot.

        Returns
        -------
        list of Lot
        """
        return list(self._lots.values())

    def all_products(self) -> list[Product]:
        """Return every product.

        Returns
        -------
        list of Product
        """
        return list(self._products.values())

    def all_shipments(self) -> list[Shipment]:
        """Return every shipment.

        Returns
        -------
        list of Shipment
        """
        return list(self._shipments.values())

    def sensor_log(self, shipment_id: str) -> TemperatureLog | None:
        """Return the temperature log of a shipment.

        Parameters
        ----------
        shipment_id : str
            For example ``SHP-9002``.

        Returns
        -------
        TemperatureLog or None
        """
        return self._logs.get(shipment_id)

    def regulatory_rule(self, jurisdiction: str) -> dict | None:
        """Return the regulatory rules of a jurisdiction.

        Parameters
        ----------
        jurisdiction : str
            ``US``, ``EU`` or ``IN``.

        Returns
        -------
        dict or None
        """
        return self._rules.get(jurisdiction)

    def incidents(self) -> list[Incident]:
        """Return the historical incidents.

        Returns
        -------
        list of Incident
        """
        return list(self._incidents)


def open_store(url: str | Path = config.DATA_DIR) -> DataStore:
    """Open the data store that matches a URL or path.

    Parameters
    ----------
    url : str or Path, optional
        A folder path loads the exported files. ``sqlite://`` and
        ``postgresql://`` are reserved for Phase 2.

    Returns
    -------
    DataStore
        The opened store.

    Raises
    ------
    NotImplementedError
        For database URLs, which come in Phase 2.
    ValueError
        For any other scheme or a folder that does not exist.

    Examples
    --------
    >>> open_store("sqlite:///erp.db")
    Traceback (most recent call last):
    ...
    NotImplementedError: database stores come in Phase 2: sqlite:///erp.db
    """
    text = str(url)
    if text.startswith(("sqlite://", "postgresql://")):
        raise NotImplementedError(f"database stores come in Phase 2: {text}")
    if "://" in text:
        raise ValueError(f"unsupported store URL: {text}")
    path = Path(text)
    if not path.is_dir():
        raise ValueError(f"data folder not found: {path}")
    return FileStore(path)
