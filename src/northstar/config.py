"""Central configuration for the pilot.

Paths, the scenario date, the thresholds from the SOPs and the model settings
live here. Every number a rule depends on comes from this module or from the
client data, never from a ticket or from model output.

The module reads ``.env`` through python-dotenv. Values that are empty or still
in the ``<...>`` placeholder form count as not set.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

# Paths
DATA_DIR = ROOT / "client_data"
EXPORTS_DIR = DATA_DIR / "structured_exports"
POLICY_DIR = DATA_DIR / "policies_and_sops"
TICKETS_DIR = DATA_DIR / "incoming_tickets"
INCIDENTS_FILE = DATA_DIR / "historical_incidents.csv"
RUNTIME_DIR = ROOT / "runtime"
TRACE_DIR = RUNTIME_DIR / "traces"
ERP_DB_PATH = RUNTIME_DIR / "erp.sqlite"

# Scenario date: every licence and expiry check uses this date (scope default D9).
SCENARIO_DATE = date(2026, 12, 1)

# SOP-03 credit tiers
CREDIT_TIER1_LIMIT = 2500.0
CREDIT_OPS_LEAD_LIMIT = 15000.0
# Phase 1 boundary: the pilot prepares credit memos only up to this amount (P2).
PILOT_CREDIT_LIMIT = 2500.0

# SOP-02
RESHIP_CONFIRM_LIMIT = 5000.0
MIN_EXPIRY_DAYS = 30

# SOP-06
EU_QP_EXCURSION_HOURS = 4.0
INDIA_RECALL_DUTY_HOURS = 4
INDIA_RECALL_DUTY_STAFF = "STF-108"
EU_QP_STAFF = "STF-110"

# SOP-07
CARRIER_CLAIM_MIN_VALUE = 5000.0
CARRIER_CLAIMS_STAFF = "STF-117"

# Scope default D3: STF-114 is a Compliance Officer and is not counted as a QP.
NOT_COUNTED_AS_QP = frozenset({"STF-114"})

# Hub to region. The first two letters of a hub name its region.
HUB_REGION = {
    "IN-BLR": "IN",
    "IN-HYD": "IN",
    "US-EWR": "US",
    "EU-FRA": "EU",
}

# Peak temperature ceilings from PRODUCT_STABILITY_HANDBOOK.md, per class and band.
# Classes marked "product-specific" in the handbook (Controlled_Substance,
# Gene_Therapy) have no class ceiling here.
PEAK_CEILING_BY_PRODUCT = {"PRD-106": 20.0}
PEAK_CEILING_BY_CLASS_BAND = {
    ("Biologic", "chilled"): 15.0,
    ("mRNA_Vaccine", "ultra_cold"): -50.0,
    ("mRNA_Vaccine", "frozen"): -10.0,
    ("Diagnostics_Ambient", "ambient"): 35.0,
    ("Diagnostics_Ambient", "chilled"): 20.0,
}

# Model settings
_PLACEHOLDER_PREFIX = "<"


def env(name: str, default: str | None = None) -> str | None:
    """Read an environment variable, treating placeholders as not set.

    Parameters
    ----------
    name : str
        Name of the variable.
    default : str | None, optional
        Value returned when the variable is missing, empty or a placeholder.

    Returns
    -------
    str | None
        The stripped value, or ``default``.

    Examples
    --------
    >>> env("SURELY_NOT_SET_VARIABLE", "x")
    'x'
    """
    value = os.getenv(name, "").strip()
    if not value or value.startswith(_PLACEHOLDER_PREFIX):
        return default
    return value


DEFAULT_MODELS = {
    "anthropic": {"router": "claude-haiku-5-5", "strong": "claude-sonnet-5-5"},
    "openai": {"router": None, "strong": None},
}

LLM_PROVIDER = (env("LLM_PROVIDER", "anthropic") or "anthropic").lower()
ERP_URL = env("NORTHSTAR_ERP_URL", "http://127.0.0.1:8001")

# Prices in USD per million tokens (input, output). Source: Anthropic model
# table in the official claude-api reference, cached 2026-11-03. OpenAI prices
# are not filled in, so the cost of an OpenAI call is reported as unknown.
PRICES_PER_MTOK = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
}

LANGSMITH_TRACING = (env("LANGSMITH_TRACING", "") or "").lower() == "true"
LANGSMITH_ENDPOINT = env("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com")
LANGSMITH_PROJECT = env("LANGSMITH_PROJECT", "northstar-ops-pilot")


def model_for(kind: str, provider: str | None = None) -> str | None:
    """Model name for a job, with the override from ``.env`` if set.

    Parameters
    ----------
    kind : str
        ``router`` or ``strong``.
    provider : str | None, optional
        ``anthropic`` or ``openai``. Defaults to ``LLM_PROVIDER``.

    Returns
    -------
    str | None
        None when neither an override nor a default exists.

    Raises
    ------
    ValueError
        When the override does not belong to the provider (fail fast).
    """
    provider = provider or LLM_PROVIDER
    name = env(f"NORTHSTAR_MODEL_{kind.upper()}") or DEFAULT_MODELS[provider][kind]
    if name and (provider == "anthropic") != name.startswith("claude-"):
        raise ValueError(f"model {name} does not belong to provider {provider}")
    return name
