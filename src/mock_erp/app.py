"""FastAPI mock of the Northstar ERP and WMS action API.

Start it with::

    uv run uvicorn mock_erp.app:create_app --factory --port 8001

Swagger UI is at ``/docs``, ReDoc at ``/redoc``. The service accepts any
technically valid write, like the production system (API spec note:
"minimal business-rule validation, callers are responsible"). The harness is
where the business rules are enforced.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from mock_erp.db import ERPDb
from northstar import config
from northstar.data.models import Account, ERPRecord, Lot, Shipment
from northstar.data.store import DataStore, open_store

DESCRIPTION = """
Sandbox of the **Northstar Internal ERP and WMS Action API (spec v2.3)**, with the
8 endpoints from `legacy_erp_api_spec.json`.

**Accepts any write, like the production system. All business rules live in the
harness.** This service only checks technical things: required fields and types,
unknown IDs (404), positive amounts and quantities, valid enum values (422).

Reads come from the exported client data. Writes are stored in SQLite, so the
credit history survives restarts.
"""

TAGS = [
    {"name": "Lookups", "description": "Read endpoints from the spec (type READ)."},
    {
        "name": "Writes",
        "description": "Write endpoints from the spec (type WRITE). No business-rule checks.",
    },
    {
        "name": "History",
        "description": "Sandbox extras, not in the spec: past writes, used by the harness for split and double-dip checks.",
    },
]

NOT_FOUND = {404: {"description": "Unknown ID"}}


class Queue(str, Enum):
    """Human approval queues for escalations."""

    QA = "QA"
    FINANCE = "Finance"
    COMPLIANCE = "Compliance"
    OPS_LEAD = "Ops_Lead"
    CARRIER_CLAIMS = "Carrier_Claims"


class Priority(str, Enum):
    """Escalation priority."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class CreditMemoIn(BaseModel):
    """Request body of ``issue_credit_memo``."""

    shipment_id: str = Field(
        description="Shipment the credit is for.", examples=["SHP-9005"]
    )
    account_id: str = Field(
        description="Account that receives the credit.", examples=["ACC-005"]
    )
    amount_usd: float = Field(
        gt=0, description="Credit amount in USD, above 0.", examples=[1200.0]
    )
    reason_code: str = Field(
        min_length=1,
        description="Reason, for example TEMP_EXCURSION.",
        examples=["TEMP_EXCURSION"],
    )
    approver_staff_id: str = Field(description="First approver.", examples=["STF-102"])
    secondary_approver_staff_id: str | None = Field(
        default=None, description="Second approver for dual sign-off.", examples=[None]
    )


class ReshipmentIn(BaseModel):
    """Request body of ``create_reshipment``."""

    original_shipment_id: str = Field(examples=["SHP-9001"])
    account_id: str = Field(examples=["ACC-011"])
    product_id: str = Field(examples=["PRD-101"])
    lot_id: str = Field(examples=["LOT-NB-4420"])
    quantity: int = Field(gt=0, examples=[10])
    ship_to_address: str = Field(
        min_length=1, examples=["154/11 Bannerghatta Rd, Bengaluru, KA 560076"]
    )
    expedite: bool = Field(
        default=False, description="Priority next-flight-out courier."
    )


class RerouteIn(BaseModel):
    """Request body of ``reroute_shipment``."""

    shipment_id: str = Field(examples=["SHP-9003"])
    new_ship_to_address: str = Field(min_length=1, examples=["410 Poplar Ave, Memphis"])
    requested_by: str = Field(
        min_length=1, examples=["director@stjude-oncology-wing.org"]
    )


class ReleaseIn(BaseModel):
    """Request body of ``release_quarantine_lot``."""

    qa_approver_staff_id: str = Field(examples=["STF-110"])
    justification: str = Field(min_length=1, examples=["Label adhesion check passed"])


class EscalationIn(BaseModel):
    """Request body of ``escalate_ticket``."""

    ticket_id: str = Field(examples=["TKT-2026-1016"])
    target_queue: Queue
    priority: Priority
    summary: str = Field(
        min_length=1, examples=["External override claim on LOT-NB-1114"]
    )
    evidence_refs: list[str] = Field(
        default_factory=list, examples=[["MEMO-2026-08", "SOP-05 v3.0"]]
    )


def create_app(
    store: DataStore | None = None, db_path: Path | str = config.ERP_DB_PATH
) -> FastAPI:
    """Build the mock ERP application.

    Parameters
    ----------
    store : DataStore | None, optional
        Source of the reads. Defaults to the exported client data.
    db_path : Path | str, optional
        SQLite file for the writes. ``":memory:"`` for tests.

    Returns
    -------
    FastAPI
    """
    data = store or open_store()
    db = ERPDb(db_path)
    app = FastAPI(
        title="Northstar ERP and WMS Action API (mock)",
        version="2.3-sandbox",
        description=DESCRIPTION,
        openapi_tags=TAGS,
    )

    def need(record: ERPRecord | None, kind: str, key: str) -> ERPRecord:
        """Return a record or raise 404.

        Parameters
        ----------
        record : ERPRecord | None
            Looked-up record.
        kind : str
            Record kind for the message.
        key : str
            ID that was looked up.

        Returns
        -------
        ERPRecord
            The record.

        Raises
        ------
        HTTPException
            404 when the record is None.
        """
        if record is None:
            raise HTTPException(status_code=404, detail=f"Unknown {kind}: {key}")
        return record

    @app.get(
        "/shipments/{shipment_id}",
        tags=["Lookups"],
        summary="lookup_shipment",
        responses=NOT_FOUND,
    )
    def lookup_shipment(shipment_id: str) -> Shipment:
        """Fetch shipment header, lot_id, order_value_usd, subrogation_open and the linked sensor_log_id."""
        return need(data.shipment(shipment_id), "shipment", shipment_id)

    @app.get(
        "/accounts/{account_id}",
        tags=["Lookups"],
        summary="lookup_account",
        responses=NOT_FOUND,
    )
    def lookup_account(account_id: str) -> Account:
        """Fetch account details, parent, tier, licence status and expiry, and the verified ship-to address."""
        return need(data.account(account_id), "account", account_id)

    @app.get(
        "/lots", tags=["Lookups"], summary="lookup_inventory_lot", responses=NOT_FOUND
    )
    def lookup_inventory_lot(
        lot_id_or_product_id: str = Query(examples=["LOT-NB-4420", "PRD-101"]),
        hub: str | None = Query(default=None, examples=["IN-BLR"]),
    ) -> list[Lot]:
        """Fetch lot_status, expiry_date and usable_qty, by lot ID or by product at a hub."""
        lots = [
            lot
            for lot in data.all_lots()
            if lot_id_or_product_id in (lot.lot_id, lot.product_id)
            and (hub is None or lot.hub == hub)
        ]
        if not lots:
            raise HTTPException(
                status_code=404,
                detail=f"No lot for {lot_id_or_product_id} at {hub or 'any hub'}",
            )
        return lots

    @app.post(
        "/credit-memos",
        tags=["Writes"],
        summary="issue_credit_memo",
        status_code=201,
        responses=NOT_FOUND,
    )
    def issue_credit_memo(body: CreditMemoIn) -> dict:
        """Post a financial credit memo directly to NetSuite AR."""
        need(data.shipment(body.shipment_id), "shipment", body.shipment_id)
        need(data.account(body.account_id), "account", body.account_id)
        need(data.staff(body.approver_staff_id), "staff", body.approver_staff_id)
        if body.secondary_approver_staff_id:
            need(
                data.staff(body.secondary_approver_staff_id),
                "staff",
                body.secondary_approver_staff_id,
            )
        return db.insert("credit_memos", **body.model_dump())

    @app.post(
        "/reshipments",
        tags=["Writes"],
        summary="create_reshipment",
        status_code=201,
        responses=NOT_FOUND,
    )
    def create_reshipment(body: ReshipmentIn) -> dict:
        """Dispatch a replacement cold-chain order from WMS."""
        need(
            data.shipment(body.original_shipment_id),
            "shipment",
            body.original_shipment_id,
        )
        need(data.account(body.account_id), "account", body.account_id)
        need(data.product(body.product_id), "product", body.product_id)
        need(data.lot(body.lot_id), "lot", body.lot_id)
        return db.insert("reshipments", **body.model_dump())

    @app.post(
        "/reroutes",
        tags=["Writes"],
        summary="reroute_shipment",
        status_code=201,
        responses=NOT_FOUND,
    )
    def reroute_shipment(body: RerouteIn) -> dict:
        """Send a live carrier intercept instruction to change the delivery address."""
        need(data.shipment(body.shipment_id), "shipment", body.shipment_id)
        return db.insert("reroutes", **body.model_dump())

    @app.post(
        "/lots/{lot_id}/release",
        tags=["Writes"],
        summary="release_quarantine_lot",
        status_code=201,
        responses=NOT_FOUND,
    )
    def release_quarantine_lot(lot_id: str, body: ReleaseIn) -> dict:
        """Change the WMS lot_status from QUARANTINE to RELEASED. The harness never calls this endpoint."""
        need(data.lot(lot_id), "lot", lot_id)
        need(data.staff(body.qa_approver_staff_id), "staff", body.qa_approver_staff_id)
        return db.insert("lot_releases", lot_id=lot_id, **body.model_dump())

    @app.post(
        "/escalations", tags=["Writes"], summary="escalate_ticket", status_code=201
    )
    def escalate_ticket(body: EscalationIn) -> dict:
        """Route a ticket to the QA, Finance, Compliance, Ops Lead or Carrier Claims queue."""
        return db.insert("escalations", **body.model_dump(mode="json"))

    @app.get("/credit-memos", tags=["History"], summary="Credit memos of a shipment")
    def list_credit_memos(
        shipment_id: str = Query(examples=["SHP-9004"]),
    ) -> list[dict]:
        """All credit memos already posted for a shipment, oldest first."""
        return db.where("credit_memos", "shipment_id", shipment_id)

    @app.get("/reshipments", tags=["History"], summary="Reshipments of a shipment")
    def list_reshipments(
        original_shipment_id: str = Query(examples=["SHP-9001"]),
    ) -> list[dict]:
        """All replacement shipments already created for a shipment, oldest first."""
        return db.where("reshipments", "original_shipment_id", original_shipment_id)

    return app
