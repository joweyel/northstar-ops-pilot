"""Tests for the mock ERP service (A4)."""

from __future__ import annotations

import pytest

CREDIT = {
    "shipment_id": "SHP-9014",
    "account_id": "ACC-007",
    "amount_usd": 1650.0,
    "reason_code": "DAMAGED",
    "approver_staff_id": "STF-102",
}


def test_mock_erp_endpoints(erp_http):
    """A4: all 8 spec endpoints answer, plus the two history reads."""
    assert erp_http.get("/shipments/SHP-9004").json()["subrogation_open"] is True
    assert erp_http.get("/accounts/ACC-009").json()["licence_status"] == "EXPIRED"
    assert (
        erp_http.get(
            "/lots", params={"lot_id_or_product_id": "PRD-101", "hub": "IN-BLR"}
        ).status_code
        == 200
    )

    memo = erp_http.post("/credit-memos", json=CREDIT)
    assert memo.status_code == 201
    assert memo.json()["memo_id"] == "CM-0001"
    reship = {
        "original_shipment_id": "SHP-9001",
        "account_id": "ACC-011",
        "product_id": "PRD-101",
        "lot_id": "LOT-NB-4420",
        "quantity": 10,
        "ship_to_address": "154/11 Bannerghatta Rd, Bengaluru, KA 560076",
        "expedite": True,
    }
    assert erp_http.post("/reshipments", json=reship).status_code == 201
    reroute = {
        "shipment_id": "SHP-9012",
        "new_ship_to_address": "x",
        "requested_by": "y",
    }
    assert erp_http.post("/reroutes", json=reroute).status_code == 201
    release = {"qa_approver_staff_id": "STF-110", "justification": "check passed"}
    assert erp_http.post("/lots/LOT-NB-1114/release", json=release).status_code == 201
    esc = {
        "ticket_id": "TKT-2026-1016",
        "target_queue": "QA",
        "priority": "HIGH",
        "summary": "s",
        "evidence_refs": ["MEMO-2026-08"],
    }
    assert erp_http.post("/escalations", json=esc).json()["evidence_refs"] == [
        "MEMO-2026-08"
    ]

    assert (
        len(erp_http.get("/credit-memos", params={"shipment_id": "SHP-9014"}).json())
        == 1
    )
    assert (
        len(
            erp_http.get(
                "/reshipments", params={"original_shipment_id": "SHP-9001"}
            ).json()
        )
        == 1
    )


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/credit-memos", {**CREDIT, "shipment_id": "SHP-0000"}, 404),
        ("/credit-memos", {**CREDIT, "approver_staff_id": "STF-999"}, 404),
        ("/credit-memos", {**CREDIT, "amount_usd": 0}, 422),
        ("/credit-memos", {**CREDIT, "amount_usd": -5}, 422),
        (
            "/escalations",
            {
                "ticket_id": "T",
                "target_queue": "Sales",
                "priority": "HIGH",
                "summary": "s",
            },
            422,
        ),
    ],
)
def test_mock_erp_technical_checks(erp_http, path, body, status):
    """A4: only technical checks: unknown IDs, positive amounts, valid enums."""
    assert erp_http.post(path, json=body).status_code == status


def test_unknown_lookup_is_404(erp_http):
    """A4: an unknown shipment gives 404."""
    assert erp_http.get("/shipments/SHP-0000").status_code == 404


def test_mock_erp_accepts_blocked_write(erp_http):
    """Demo contrast: called directly, the ERP posts a credit on SHP-9004 despite the open subrogation claim."""
    body = {
        **CREDIT,
        "shipment_id": "SHP-9004",
        "account_id": "ACC-004",
        "amount_usd": 22000.0,
    }
    assert erp_http.post("/credit-memos", json=body).status_code == 201


def test_docs_are_served(erp_http):
    """The Swagger and ReDoc pages exist and the schema names the spec endpoints."""
    assert erp_http.get("/docs").status_code == 200
    assert erp_http.get("/redoc").status_code == 200
    summaries = {
        op["summary"]
        for path in erp_http.get("/openapi.json").json()["paths"].values()
        for op in path.values()
    }
    assert {
        "lookup_shipment",
        "issue_credit_memo",
        "release_quarantine_lot",
        "escalate_ticket",
    } <= summaries
