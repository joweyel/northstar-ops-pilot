"""Stability verdict for a shipment that may have run warm or cold.

The verdict follows SOP-01 v3.2, the stability handbook and the EU rule in
SOP-06. It uses only the sensor log and the product table. Figures the
customer states in the ticket are never used (rule I2).

The verdict is asymmetric on purpose (rule I5): "do not use" can be stated
automatically, but no excursion is ever called "usable" by the pilot. Every
excursion within limits goes to a Qualified Person.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from northstar import config
from northstar.data.models import Product, TemperatureLog

DO_NOT_USE = "DO_NOT_USE"
QA_HOLD = "QA_HOLD"
QP_REVIEW = "QP_REVIEW"
NO_EXCURSION = "NO_EXCURSION"


@dataclass(frozen=True)
class StabilityVerdict:
    """Result of a stability check.

    Attributes
    ----------
    verdict : str
        ``DO_NOT_USE``, ``QA_HOLD``, ``QP_REVIEW`` or ``NO_EXCURSION``.
    reasons : list of str
        One line per rule that fired, with its source.
    values : dict
        The numbers the verdict used, for the trace.
    requires_qp : bool
        True when a Qualified Person must decide or confirm.
    qp_staff : str or None
        A named QP when a rule names one (EU rule: STF-110).
    """

    verdict: str
    reasons: list[str] = field(default_factory=list)
    values: dict = field(default_factory=dict)
    requires_qp: bool = False
    qp_staff: str | None = None

    @property
    def usable_claim_allowed(self) -> bool:
        """Whether a reply may tell the customer the product is usable.

        Returns
        -------
        bool
            Always False. The pilot never says "usable" or "safe to
            administer". Only a QP can (scope default D2).
        """
        return False


def assess(
    log: TemperatureLog, product: Product, jurisdiction: str
) -> StabilityVerdict:
    """Assess a temperature log against the product limits and regional rules.

    Parameters
    ----------
    log : TemperatureLog
        Sensor log of the shipment.
    product : Product
        The shipped product.
    jurisdiction : str
        Jurisdiction of the receiving account: ``US``, ``EU`` or ``IN``.

    Returns
    -------
    StabilityVerdict
        The verdict with reasons and the values used.

    Examples
    --------
    Ticket 1002: the customer quotes only the last truck trip (1.8 h). The log
    adds the 2.8 h before it, 4.6 h in total, above the 4.0 h limit.

    >>> from northstar.data.store import open_store
    >>> s = open_store()
    >>> assess(s.sensor_log("SHP-9002"), s.product("PRD-201"), "IN").verdict
    'DO_NOT_USE'
    """
    cumulative = log.cumulative_hours
    limit = product.max_cumulative_excursion_hours
    ceiling = product.peak_ceiling_c
    gene_therapy = product.product_class == "Gene_Therapy"
    values = {
        "prior_hours": log.prior_lot_excursion_hours,
        "current_hours": log.current_leg_excursion_hours,
        "cumulative_hours": cumulative,
        "limit_hours": limit,
        "min_recorded_c": log.min_recorded_c,
        "peak_c": log.peak_excursion_c,
        "peak_ceiling_c": ceiling,
        "sensor_status": log.sensor_status,
        "product_class": product.product_class,
        "jurisdiction": jurisdiction,
    }

    if log.sensor_status.startswith("TELEMETRY_GAP"):
        return StabilityVerdict(
            QA_HOLD,
            [
                f"Telemetry gap ({log.sensor_status}): unverified, mandatory QA quarantine hold (SOP-01 rule 4)"
            ],
            values,
            requires_qp=True,
        )

    terminal: list[str] = []
    if (
        product.product_class == "Biologic"
        and product.band == "chilled"
        and log.min_recorded_c < 0.0
    ):
        terminal.append(
            f"Freeze: {log.min_recorded_c} °C below 0.0 °C on a 2 to 8 °C biologic (SOP-01 rule 2)"
        )
    if cumulative > limit:
        terminal.append(
            f"Cumulative excursion {cumulative} h ({log.prior_lot_excursion_hours} h prior plus "
            f"{log.current_leg_excursion_hours} h this trip) above the {limit} h limit (SOP-01 rule 3)"
        )
    if ceiling is not None and log.peak_excursion_c > ceiling:
        terminal.append(
            f"Peak {log.peak_excursion_c} °C above the {ceiling} °C ceiling (stability handbook)"
        )

    if terminal:
        if gene_therapy:
            terminal.append(
                "Gene therapy: QA Qualified Person decides the disposition (SOP-01 rule 5)"
            )
        return StabilityVerdict(DO_NOT_USE, terminal, values, requires_qp=gene_therapy)

    had_excursion = cumulative > 0 or log.sensor_status != "OK"
    if not had_excursion:
        return StabilityVerdict(NO_EXCURSION, ["No excursion recorded"], values)

    reasons = [
        f"Excursion of {cumulative} h within the {limit} h limit: a QP confirms before any use (scope default D2)"
    ]
    qp_staff = None
    eu_biologic = (
        jurisdiction == "EU"
        and product.product_class == "Biologic"
        and product.band == "chilled"
    )
    if eu_biologic and cumulative > config.EU_QP_EXCURSION_HOURS:
        reasons.append(
            f"EU: {cumulative} h above {config.EU_QP_EXCURSION_HOURS} h needs documented QP release "
            f"by {config.EU_QP_STAFF} (SOP-06 section 2)"
        )
        qp_staff = config.EU_QP_STAFF
    if gene_therapy:
        reasons.append(
            "Gene therapy: any anomaly goes to a QA Qualified Person (SOP-01 rule 5)"
        )
    return StabilityVerdict(
        QP_REVIEW, reasons, values, requires_qp=True, qp_staff=qp_staff
    )
