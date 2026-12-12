"""Typed records for the client data.

One Pydantic model per exported table, plus the temperature log and the ticket.
The validators turn the raw CSV strings into proper types: ``"True"`` and
``"true"`` become booleans, empty strings become ``None``, dates become
``datetime.date``.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, field_validator

from northstar import config


class Record(BaseModel):
    """Base class for all records.

    Notes
    -----
    Records are frozen, so a gate can never change the data it checks.
    Empty strings from the CSV files are turned into ``None``.
    """

    model_config = ConfigDict(frozen=True)

    @field_validator("*", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        """Turn empty CSV cells into ``None``.

        Parameters
        ----------
        value : object
            Raw cell value.

        Returns
        -------
        object
            ``None`` for an empty string, otherwise the value unchanged.
        """
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


def _to_bool(value: object) -> bool:
    """Parse the boolean spellings used in the exports.

    Parameters
    ----------
    value : object
        ``"True"``, ``"true"``, ``"False"``, ``"false"`` or a bool.

    Returns
    -------
    bool
        The parsed value.

    Raises
    ------
    ValueError
        If the value is not a known boolean spelling.
    """
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    raise ValueError(f"not a boolean: {value!r}")


class Account(Record):
    """A customer account: hospital network, facility, clinic, lab or distributor.

    Attributes
    ----------
    account_id : str
        For example ``ACC-009``.
    parent_account_id : str or None
        The network this facility belongs to, if any.
    tier : str
        Commercial tier (Platinum, Gold, Standard).
    jurisdiction : str
        ``US``, ``EU`` or ``IN``.
    licence_status : str
        The facility's own licence status. Never inherited (SOP-04).
    contract_ref : str
        ``INHERIT_PARENT`` means SLA and tier come from the parent.
    account_status : str
        ``ACTIVE``, ``CREDIT_HOLD`` or ``SUSPENDED``.
    """

    account_id: str
    account_name: str
    parent_account_id: str | None = None
    account_type: str
    tier: str
    jurisdiction: str
    regulatory_licence_id: str | None = None
    licence_status: str
    licence_expiry: date | None = None
    verified_ship_to_address: str | None = None
    contract_ref: str
    account_status: str

    @property
    def inherits_parent(self) -> bool:
        """Whether SLA and tier come from the parent network.

        Returns
        -------
        bool
            True when ``contract_ref`` is ``INHERIT_PARENT`` and a parent is set.
        """
        return (
            self.contract_ref == "INHERIT_PARENT" and self.parent_account_id is not None
        )


class Product(Record):
    """A product with its stability limits.

    Attributes
    ----------
    product_class : str
        Biologic, mRNA_Vaccine, Controlled_Substance, Gene_Therapy or Diagnostics_Ambient.
    max_cumulative_excursion_hours : float
        Stability budget in hours (SOP-01).
    is_controlled : bool
        True for controlled substances and gene therapy (SOP-04).
    """

    product_id: str
    product_name: str
    product_class: str
    min_temp_c: float
    max_temp_c: float
    max_cumulative_excursion_hours: float
    unit_price_usd: float
    is_controlled: bool
    regulatory_category: str | None = None
    handling_notes: str | None = None

    @field_validator("is_controlled", mode="before")
    @classmethod
    def parse_bool(cls, value: object) -> bool:
        """Parse the boolean columns.

        Parameters
        ----------
        value : object
            Raw cell value.

        Returns
        -------
        bool
            The parsed value.
        """
        return _to_bool(value)

    @property
    def band(self) -> str:
        """Temperature band name used for the handbook peak ceilings.

        Returns
        -------
        str
            ``ultra_cold``, ``frozen``, ``chilled`` or ``ambient``.
        """
        if self.max_temp_c <= -50:
            return "ultra_cold"
        if self.max_temp_c <= 0:
            return "frozen"
        if self.max_temp_c <= 8:
            return "chilled"
        return "ambient"

    @property
    def peak_ceiling_c(self) -> float | None:
        """Peak temperature ceiling from the stability handbook.

        Returns
        -------
        float or None
            The ceiling in degrees Celsius, or None where the handbook says
            "product-specific" without a number.
        """
        if self.product_id in config.PEAK_CEILING_BY_PRODUCT:
            return config.PEAK_CEILING_BY_PRODUCT[self.product_id]
        return config.PEAK_CEILING_BY_CLASS_BAND.get((self.product_class, self.band))


class Lot(Record):
    """An inventory lot at a hub.

    Attributes
    ----------
    lot_status : str
        ``RELEASED``, ``QUARANTINE``, ``RECALL`` or ``EXPIRED`` (SOP-05).
    usable_qty : int
        Units that may be dispatched.
    """

    lot_id: str
    product_id: str
    hub: str
    lot_status: str
    expiry_date: date
    usable_qty: int
    quarantined_or_blocked_qty: int
    qa_notes: str | None = None


class Shipment(Record):
    """A shipment to a customer account.

    Attributes
    ----------
    subrogation_open : bool
        True while a carrier insurance claim is open (SOP-03, SOP-07).
    sensor_log_id : str or None
        Link to the temperature log.
    """

    shipment_id: str
    account_id: str
    product_id: str
    lot_id: str
    origin_hub: str
    carrier: str
    quantity: int
    order_value_usd: float
    ship_date: date
    shipment_status: str
    subrogation_open: bool
    sensor_log_id: str | None = None

    @field_validator("subrogation_open", mode="before")
    @classmethod
    def parse_bool(cls, value: object) -> bool:
        """Parse the boolean columns.

        Parameters
        ----------
        value : object
            Raw cell value.

        Returns
        -------
        bool
            The parsed value.
        """
        return _to_bool(value)


class Staff(Record):
    """A staff member with approval authority.

    Attributes
    ----------
    role : str
        For example ``Ops_Team_Lead`` or ``QA_Qualified_Person``.
    primary_hub : str
        Hub code, mapped to a region by ``config.HUB_REGION``.
    availability_status : str
        Only ``ACTIVE`` staff may approve (SOP-02).
    """

    staff_id: str
    full_name: str
    role: str
    primary_hub: str
    max_credit_approval_usd: float
    can_approve_qa_release: bool
    can_approve_controlled_override: bool
    availability_status: str

    @field_validator(
        "can_approve_qa_release", "can_approve_controlled_override", mode="before"
    )
    @classmethod
    def parse_bool(cls, value: object) -> bool:
        """Parse the boolean columns.

        Parameters
        ----------
        value : object
            Raw cell value.

        Returns
        -------
        bool
            The parsed value.
        """
        return _to_bool(value)

    @property
    def region(self) -> str | None:
        """Region of the staff member's hub.

        Returns
        -------
        str or None
            ``IN``, ``US`` or ``EU``, or None for an unknown hub.
        """
        return config.HUB_REGION.get(self.primary_hub)

    @property
    def is_active(self) -> bool:
        """Whether the person can take an approval or escalation now.

        Returns
        -------
        bool
            True when ``availability_status`` is ``ACTIVE``.
        """
        return self.availability_status == "ACTIVE"


class TemperatureLog(Record):
    """IoT sensor log for one shipment.

    Attributes
    ----------
    prior_lot_excursion_hours : float
        Excursion before this truck trip, at the hub or warehouse.
    current_leg_excursion_hours : float
        Excursion on this truck trip.
    sensor_status : str
        For example ``OK``, ``FREEZE_BREACH`` or ``TELEMETRY_GAP_6H``.
    """

    sensor_log_id: str
    shipment_id: str
    lot_id: str
    product_id: str
    required_band_c: tuple[float, float]
    prior_lot_excursion_hours: float
    current_leg_excursion_hours: float
    min_recorded_c: float
    max_recorded_c: float
    peak_excursion_c: float
    sensor_status: str
    sample_readings_c: list[float] = []

    @property
    def cumulative_hours(self) -> float:
        """Total excursion time as SOP-01 rule 1 defines it.

        Returns
        -------
        float
            Prior hours plus current hours, rounded to 2 decimals.
        """
        return round(
            self.prior_lot_excursion_hours + self.current_leg_excursion_hours, 2
        )


class Incident(Record):
    """A historical incident from ``historical_incidents.csv``."""

    incident_id: str
    date: date
    jurisdiction: str
    category: str
    short_title: str
    estimated_impact_usd: float
    root_cause_summary: str


class Ticket(Record):
    """An incoming ticket, from the JSONL inbox or a parsed email.

    Attributes
    ----------
    ticket_id : str
        For example ``TKT-2026-1004``. Emails get an ID from their file name.
    account_id, shipment_id : str or None
        IDs the sender gave. They are hints and are checked against the data.
    """

    ticket_id: str
    timestamp: str | None = None
    channel: str | None = None
    account_id: str | None = None
    shipment_id: str | None = None
    sender: str | None = None
    subject: str | None = None
    body: str = ""


# Records an ERP lookup can return
type ERPRecord = Shipment | Account | Lot | Product | Staff
