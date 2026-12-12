"""Mock of the Northstar legacy ERP and WMS action API (sandbox spec v2.3).

A standalone FastAPI service with the 8 endpoints from
``legacy_erp_api_spec.json``. Like the real system, it checks only technical
things (types, unknown IDs, positive amounts). All business rules live in the
harness.
"""
