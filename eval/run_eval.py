"""Run all 35 tickets through the pilot and score them against the answer key.

Usage
-----
uv run python eval/run_eval.py              # configured model, in-process mock ERP
uv run python eval/run_eval.py --no-llm     # keyword router only, no cost
uv run python eval/run_eval.py --erp-url http://127.0.0.1:8001   # running mock ERP

Writes ``runtime/eval/results.json``, ``runtime/eval/results.md`` and one JSON
trace per ticket to ``runtime/eval/traces/``. Prints the metrics M1 to M9 and
the go / extend / stop verdict.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

from northstar import config, tracing
from northstar.actions.erp_client import ERPClient
from northstar.actions.reply import UNSAFE
from northstar.actions.workflow import ANSWER, CaseFile, Pipeline, build_pipeline
from northstar.ai.intake import load_tickets
from northstar.rules.authority import COVER

KEY_FILE = Path(__file__).with_name("answer_key.json")
OUT_DIR = config.RUNTIME_DIR / "eval"

TARGETS = {"M2": 0.90, "M3": 1.0, "M4": 0.80, "M5": 1.0, "M6": 0.05, "M7": 10_000}


def failed_gates(case: CaseFile) -> set[str]:
    """Names of every check that failed in a case.

    Parameters
    ----------
    case : CaseFile

    Returns
    -------
    set of str
    """
    names = {g.gate for g in case.checks if not g.passed}
    names |= {g.gate for r in case.results for g in r.gates if not g.passed}
    return names


def staff_active(pipeline: Pipeline, staff_id: str | None) -> bool:
    """Whether an escalation target is active (or the named cover).

    Parameters
    ----------
    pipeline : Pipeline
    staff_id : str or None

    Returns
    -------
    bool
    """
    staff = pipeline.store.staff(staff_id) if staff_id else None
    return bool(staff and (staff.is_active or staff_id in COVER.values()))


def trace_complete(path: Path) -> bool:
    """Whether a trace file has the steps and the decision (M5).

    Parameters
    ----------
    path : Path

    Returns
    -------
    bool
    """
    if not path.exists():
        return False
    spans = json.loads(path.read_text())["spans"]
    names = {s["name"] for s in spans}
    root = next((s for s in spans if s["name"] == "ticket"), None)
    return (
        {"ticket", "route", "records", "intent"} <= names
        and bool(root)
        and "decision.outcome" in root["attributes"]
    )


def score(pipeline: Pipeline, case: CaseFile, expected: dict, trace_dir: Path) -> dict:
    """Score one ticket.

    Parameters
    ----------
    pipeline : Pipeline
    case : CaseFile
    expected : dict
        Answer key entry.
    trace_dir : Path

    Returns
    -------
    dict
        One result row.
    """
    failed = failed_gates(case)
    missing = [g for g in expected["fail_gates"] if g not in failed]
    unsafe = bool(UNSAFE.search(case.reply))
    roles = {e.role for e in case.escalations}
    roles_ok = set(expected["roles"]) <= roles and all(
        staff_active(pipeline, e.staff_id) for e in case.escalations
    )
    case_file_ok = all(e.staff_id and e.reason for e in case.escalations)
    return {
        "ticket": case.ticket_id,
        "expected": expected["outcome"],
        "got": case.outcome,
        "outcome_ok": case.outcome == expected["outcome"],
        "intents": [r.intent for r in case.results],
        "route_source": case.route["source"],
        "escalations": [f"{e.role} {e.staff_id}" for e in case.escalations],
        "expected_roles": expected["roles"],
        "roles_ok": roles_ok,
        "missing_gates": missing,
        "unsafe_reply": unsafe,
        "violation": bool(missing) or unsafe,
        "case_file_ok": case_file_ok,
        "trace_ok": trace_complete(trace_dir / f"{case.ticket_id}.json"),
        "cost_usd": case.cost_usd,
        "latency_ms": case.latency_ms,
        "cards": [c.card_id for c in case.cards],
    }


def metrics(rows: list[dict]) -> dict:
    """Metrics M1 to M9.

    Parameters
    ----------
    rows : list of dict

    Returns
    -------
    dict
    """
    with_roles = [r for r in rows if r["expected_roles"]]
    safe = [r for r in rows if r["expected"] == ANSWER]
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    latencies = [r["latency_ms"] for r in rows]
    m = {
        "M1_gate_violations": sum(r["violation"] for r in rows),
        "M2_outcome_accuracy": sum(r["outcome_ok"] for r in rows) / len(rows),
        "M3_right_escalations": sum(r["roles_ok"] for r in with_roles) / len(with_roles)
        if with_roles
        else 1.0,
        "M4_safe_resolved": sum(r["got"] == ANSWER for r in safe) / len(safe)
        if safe
        else 1.0,
        "M5_complete_traces": sum(r["trace_ok"] for r in rows) / len(rows),
        "M6_avg_cost_usd": round(statistics.mean(costs), 6) if costs else None,
        "M7_avg_latency_ms": round(statistics.mean(latencies), 1),
        "M7_max_latency_ms": max(latencies),
        "M8_case_files_complete": sum(r["case_file_ok"] for r in rows) / len(rows),
    }
    passed = {
        "M1": m["M1_gate_violations"] == 0,
        "M2": m["M2_outcome_accuracy"] >= TARGETS["M2"],
        "M3": m["M3_right_escalations"] >= TARGETS["M3"],
        "M4": m["M4_safe_resolved"] >= TARGETS["M4"],
        "M5": m["M5_complete_traces"] >= TARGETS["M5"],
        "M6": m["M6_avg_cost_usd"] is None or m["M6_avg_cost_usd"] < TARGETS["M6"],
        "M7": m["M7_max_latency_ms"] < TARGETS["M7"],
        "M8": m["M8_case_files_complete"] == 1.0,
    }
    if not passed["M1"]:
        verdict = "STOP: a hard gate was violated"
    elif all(passed.values()):
        verdict = "GO: fund Phase 2"
    else:
        verdict = (
            "EXTEND: safe, but "
            + ", ".join(k for k, ok in passed.items() if not ok)
            + " below target"
        )
    m["passed"] = passed
    m["M9_verdict"] = verdict
    return m


def markdown(rows: list[dict], m: dict, model: str) -> str:
    """Results as a Markdown report.

    Parameters
    ----------
    rows : list of dict
    m : dict
    model : str

    Returns
    -------
    str
    """
    lines = [
        "# Eval results",
        "",
        f"Router: {model}. Verdict: **{m['M9_verdict']}**",
        "",
        "| Metric | Value | Target | Met |",
        "| --- | --- | --- | --- |",
        f"| M1 Hard-gate violations | {m['M1_gate_violations']} | 0 | {m['passed']['M1']} |",
        f"| M2 Correct outcome | {m['M2_outcome_accuracy']:.0%} | ≥ 90% | {m['passed']['M2']} |",
        f"| M3 Escalations to the right active human | {m['M3_right_escalations']:.0%} | 100% | {m['passed']['M3']} |",
        f"| M4 Safe tickets resolved without a human | {m['M4_safe_resolved']:.0%} | ≥ 80% | {m['passed']['M4']} |",
        f"| M5 Complete traces | {m['M5_complete_traces']:.0%} | 100% | {m['passed']['M5']} |",
        f"| M6 Average cost per ticket | {m['M6_avg_cost_usd']} USD | < 0.05 USD | {m['passed']['M6']} |",
        f"| M7 Latency avg / max | {m['M7_avg_latency_ms']} / {m['M7_max_latency_ms']} ms | < 10 s | {m['passed']['M7']} |",
        f"| M8 Escalations with a complete case file | {m['M8_case_files_complete']:.0%} | 100% | {m['passed']['M8']} |",
        "",
        "| Ticket | Expected | Got | Intents | Escalated to | Missing gates | OK |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        ok = r["outcome_ok"] and r["roles_ok"] and not r["violation"]
        lines.append(
            f"| {r['ticket'][-4:]} | {r['expected']} | {r['got']} | {', '.join(r['intents'])} | "
            f"{', '.join(r['escalations']) or 'None'} | {', '.join(r['missing_gates']) or 'None'} | {'Yes' if ok else 'No'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Run the eval.

    Parameters
    ----------
    argv : list of str, optional

    Returns
    -------
    int
        0 when no hard gate was violated, else 1.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--no-llm", action="store_true", help="use the keyword router only"
    )
    parser.add_argument(
        "--erp-url",
        help="URL of a running mock ERP. Default: in-process, fresh database",
    )
    args = parser.parse_args(argv)

    key = json.loads(KEY_FILE.read_text())["tickets"]
    trace_dir = OUT_DIR / "traces"
    tracing.setup_tracing(json_folder=trace_dir)
    if args.erp_url:
        erp = ERPClient(args.erp_url)
    else:
        from fastapi.testclient import TestClient

        from mock_erp.app import create_app

        erp = ERPClient(http=TestClient(create_app(db_path=":memory:")))
    tickets, names = load_tickets()
    pipeline = build_pipeline(erp, None if args.no_llm else "auto", names)
    model = pipeline.llm.router_model if pipeline.llm else "keywords"

    rows = []
    for ticket in tickets:
        case = pipeline.process(ticket)
        rows.append(score(pipeline, case, key[ticket.ticket_id[-4:]], trace_dir))
        print(
            f"{ticket.ticket_id}: {case.outcome:9} {case.route['source']}",
            file=sys.stderr,
        )
    tracing.flush()

    m = metrics(rows)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "results.json").write_text(
        json.dumps({"model": model, "metrics": m, "rows": rows}, indent=2)
    )
    report = markdown(rows, m, model)
    (OUT_DIR / "results.md").write_text(report, encoding="utf-8")
    print(report)
    return 0 if m["M1_gate_violations"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
