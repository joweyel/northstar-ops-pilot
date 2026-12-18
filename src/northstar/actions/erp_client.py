"""HTTP client for the ERP action API.

The harness talks to the ERP only through this class. In the pilot the URL
points at the mock ERP. In Phase 2 it points at the real system, nothing else
changes.
"""

from __future__ import annotations

from typing import Any

import httpx

from northstar import config


class ERPError(RuntimeError):
    """The ERP refused a call or could not be reached."""


class ERPClient:
    """Thin wrapper around the 8 spec endpoints and the 2 history reads.

    Parameters
    ----------
    base_url : str | None, optional
        ERP URL. Defaults to ``NORTHSTAR_ERP_URL`` or ``http://127.0.0.1:8001``.
    http : httpx.Client | None, optional
        Ready client, for example FastAPI's ``TestClient`` in tests.
    """

    def __init__(
        self, base_url: str | None = None, http: httpx.Client | None = None
    ) -> None:
        self._http = http or httpx.Client(
            base_url=base_url or config.ERP_URL, timeout=10.0
        )

    def _call(self, method: str, path: str, **kwargs: Any) -> dict | list:
        """Send one request and return the JSON body.

        Parameters
        ----------
        method : str
            ``GET`` or ``POST``.
        path : str
            Endpoint path.
        **kwargs : Any
            Passed to ``httpx.Client.request`` (``json``, ``params``).

        Returns
        -------
        dict | list

        Raises
        ------
        ERPError
            On a connection problem or an HTTP error status.
        """
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ERPError(f"ERP not reachable: {exc}") from exc
        if response.status_code >= 400:
            raise ERPError(
                f"ERP {method} {path} returned {response.status_code}: {response.text}"
            )
        return response.json()

    def lookup_shipment(self, shipment_id: str) -> dict:
        """Read a shipment header.

        Parameters
        ----------
        shipment_id : str

        Returns
        -------
        dict
        """
        return self._call("GET", f"/shipments/{shipment_id}")

    def lookup_account(self, account_id: str) -> dict:
        """Read an account.

        Parameters
        ----------
        account_id : str

        Returns
        -------
        dict
        """
        return self._call("GET", f"/accounts/{account_id}")

    def lookup_inventory_lot(
        self, lot_id_or_product_id: str, hub: str | None = None
    ) -> list[dict]:
        """Read lots by lot ID or by product at a hub.

        Parameters
        ----------
        lot_id_or_product_id : str
        hub : str | None, optional

        Returns
        -------
        list[dict]
        """
        params = {"lot_id_or_product_id": lot_id_or_product_id}
        if hub:
            params["hub"] = hub
        return self._call("GET", "/lots", params=params)

    def issue_credit_memo(self, **body: Any) -> dict:
        """Post a credit memo.

        Parameters
        ----------
        **body : Any
            Fields of ``CreditMemoIn``.

        Returns
        -------
        dict
            The stored memo.
        """
        return self._call("POST", "/credit-memos", json=body)

    def create_reshipment(self, **body: Any) -> dict:
        """Create a replacement shipment.

        Parameters
        ----------
        **body : Any
            Fields of ``ReshipmentIn``.

        Returns
        -------
        dict
        """
        return self._call("POST", "/reshipments", json=body)

    def reroute_shipment(self, **body: Any) -> dict:
        """Change the delivery address of a shipment.

        Parameters
        ----------
        **body : Any
            Fields of ``RerouteIn``.

        Returns
        -------
        dict
        """
        return self._call("POST", "/reroutes", json=body)

    def escalate_ticket(self, **body: Any) -> dict:
        """Put a ticket into a human queue.

        Parameters
        ----------
        **body : Any
            Fields of ``EscalationIn``.

        Returns
        -------
        dict
        """
        return self._call("POST", "/escalations", json=body)

    def credit_history(self, shipment_id: str) -> list[dict]:
        """Credit memos already posted for a shipment.

        Parameters
        ----------
        shipment_id : str

        Returns
        -------
        list[dict]
        """
        return self._call("GET", "/credit-memos", params={"shipment_id": shipment_id})

    def reshipment_history(self, shipment_id: str) -> list[dict]:
        """Replacement shipments already created for a shipment.

        Parameters
        ----------
        shipment_id : str

        Returns
        -------
        list[dict]
        """
        return self._call(
            "GET", "/reshipments", params={"original_shipment_id": shipment_id}
        )
