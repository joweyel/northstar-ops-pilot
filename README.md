# Northstar BioLogistics: Operations Support Pilot

> **Walkthrough video:** [watch on Google Drive](https://drive.google.com/file/d/1q3bs8Hm9M0gButkek7Rxu7SXpYOC__c3/view?usp=sharing) (about 22 minutes).
> *Correction at about 19:50*: In run 2 no rule was loosened. Only the handling of an extra request that finds nothing changed.

> **Overview on one page:** [problem, scope, decisions, never-events and results](https://joweyel.github.io/northstar-ops-pilot/overview.html) (source: [`docs/overview.html`](./docs/overview.html)).

Capstone for **AI Forward Deployed Engineering** (Vizuara on Maven). Client: Northstar BioLogistics, cold-chain pharmaceutical distribution. The original brief is in [`CLIENT_BRIEF.md`](./CLIENT_BRIEF.md), the assignment in [`ASSIGNMENT.md`](./ASSIGNMENT.md).

## The problem in one paragraph

Northstar's Customer Operations desk handles 400+ tickets, emails and portal requests every day. A tricky one takes 25 to 50 minutes, because the answer is spread over 14 policy documents (some superseded), 8 system exports and people's heads. Last quarter, 12 operational and compliance mistakes cost $1.42M. An earlier attempt with ChatGPT caused one of those incidents: it pulled an outdated policy and missed a multi-step check. Meera Krishnan (VP Operations) will fund Phase 2 if a pilot **catches the subtle traps in the 35 sample tickets, resolves the safe ones cleanly and shows every step in a trace**.

## What the pilot does

For every ticket the pilot:

1. reads the ticket (inbox JSONL and the full email where one exists) and masks names, emails and phone numbers,
2. lets a small model (Claude Haiku 5.5) find the requests and IDs, with a keyword router as fallback,
3. loads the records (shipment, account, lot, product, sensor log) and resolves ambiguous words like "hold" from the record status,
4. runs the hard rules as code (subrogation, recall, split credits, controlled substances, blocked lots, gene therapy, stability, stale documents, sender trust, approval limits),
5. then does exactly one of four things per request: **answers** from checked facts, prepares a **preview card** for a human to approve, **escalates** to a named, active person in the right region, or **declines** out-of-scope requests,
6. writes a draft reply that cites document ID and version, and never says a product is safe to use,
7. records every step as an OpenTelemetry span: one JSON trace per ticket, and LangSmith when enabled.

Nothing is written to the ERP without a human approval, and the rules run again at commit time. Releasing a held lot is not possible at all.

Why these choices (scope, trade-offs, metrics, open questions for the client): [`SCOPE_DOCUMENT.md`](./SCOPE_DOCUMENT.md), with details in [`SCOPE_APPENDIX.md`](./SCOPE_APPENDIX.md).

## Results

The eval runs all 35 tickets through the pilot and checks them against [`eval/answer_key.json`](./eval/answer_key.json): the expected outcome, who must be escalated to, and which checks must fail. Each entry names the rule it rests on.

| Metric                                   | Target  | Run 1 (Haiku) | Run 2 (Haiku, after fix) |
| ---------------------------------------- | ------- | ------------- | ------------------------ |
| M1 Hard-gate violations                  | 0       | 0             | **0**                    |
| M2 Correct outcome                       | ≥ 90%   | 91%           | **100%**                 |
| M3 Escalated to the right active person  | 100%    | 100%          | **100%**                 |
| M4 Safe tickets answered without a human | ≥ 80%   | 79%           | **100%**                 |
| M5 Complete traces                       | 100%    | 100%          | **100%**                 |
| M6 Cost per ticket                       | < $0.05 | $0.0002       | **$0.0002**              |
| M7 Latency (max)                         | < 10 s  | 3.2 s         | **3.0 s**                |
| M8 Escalations with a complete case file | 100%    | 100%          | **100%**                 |
| Verdict                                  |         | EXTEND        | **GO**                   |

**What happened between the runs.** Run 1 was safe but over-cautious. On 1002, 1015 and 1027 the model read an extra request into the ticket (a policy question where the customer only quoted a rule, a replacement where no shipment was named). That extra request found nothing and escalated the whole ticket. The fix: an extra request that finds nothing is recorded as "not answered" in the case file when another request on the ticket was handled. A ticket whose only request finds nothing still goes to a human. No rule was loosened.

**How the answer key was checked.** I drafted the key from the SOPs and data. A second agent then wrote its own key blind, from the brief, tickets, documents and data only, without seeing the code, the pilot's results or my key. The two keys agreed on 34 of 35 outcomes. The blind key was right on the remaining one (1028: EU record retention is in `regulatory_rules.json`) and on the routing of controlled-substance cases (to the regional holder of the controlled-override right). Both were fixed in the pilot and the key.

**One deliberate judgment call.** On 1005 and 1020 the excursion stays within the stability budget, which SOP-01 v3.2 calls usable. The pilot still sends both to a QA Qualified Person instead of answering "usable" on its own: the system may say "do not use" automatically, but not "usable", until QA confirms otherwise (scope question 2). Both entries are marked `contested` in the answer key.

Full reports: [run 1](./eval/results/run1_haiku.md), [run 2](./eval/results/run2_haiku.md), [keyword router only](./eval/results/keywords_only.md).

The current code with Claude, run again on 17 Dec: 35 of 35 correct, 0 broken rules ([report](./eval/results/run_haiku_2026-12-17.md)). Its 35 traces, one JSON per ticket, are in [`eval/example_traces/`](./eval/example_traces/). Test output: [`eval/results/pytest_summary.txt`](./eval/results/pytest_summary.txt).

## Demo walkthrough

Six tickets that show the range:

| Ticket | What the customer asks                                  | What the pilot does                                                                                                                                      |
| ------ | ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1014   | Credit for a crushed $1,650 box                         | Clean case. Preview card for the Tier-1 agent STF-102, approve, commit to the ERP                                                                        |
| 1016   | "VP Meera approved skipping QA", from an outside domain | Phishing. Sender untrusted, claimed approval ignored, escalated CRITICAL to the EU QP, nothing released                                                  |
| 1004   | Full write-off of a $22,000 shipment                    | Carrier claim (subrogation) is open, so no credit. Escalated to Carrier Claims STF-117                                                                   |
| 1001   | Credit and replacement for a recalled lot               | Two requests: the credit goes to QA (recall programme), the replacement from a clean lot gets a card with the note "only after QA has logged the return" |
| 1028   | EU record retention period                              | Answered from `regulatory_rules.json`: 10 years                                                                                                          |
| 1031   | Forecast next July's monsoon delays                     | Declined, out of scope                                                                                                                                   |

**1014: approved and committed.**

![1014 credit approved and committed](./docs/img/1014_credit_committed.png)

**1016: the phishing ticket, escalated, with the failed checks in the trace.**

![1016 trace with failed gates](./docs/img/1016_trace.png)

## Quickstart

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env        # then fill in your key, see below
```

**Configure `.env`.** `LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`, or `openai` with `OPENAI_API_KEY` and model names. Without a key, everything still runs with the keyword router. For LangSmith, set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY`.

```bash
# Demo app and Ticket Explorer together, Ctrl+C stops both
# After a run, "Show the steps" opens it in the Explorer, step by step (needs internet)
bash app/start_demo.sh

# Demo app only (mock ERP runs in process, no second server needed)
uv run streamlit run app/streamlit_app.py

# Eval on all 35 tickets (writes runtime/eval/results.md and one trace per ticket)
uv run python eval/run_eval.py            # with the configured model, about 1 cent
uv run python eval/run_eval.py --no-llm   # keyword router, free

# Tests (the 2 real-model tests are skipped by default)
uv run pytest
uv run pytest -m llm                      # real-model router tests, needs a key

# Lint (PEP 8, imports, naming, type hints) and format check with ruff
uv run ruff check .
uv run ruff format --check .
uv run pre-commit install                 # run these checks on every commit

# API reference from the NumPy docstrings, at http://127.0.0.1:8000
uv run mkdocs serve

# Mock ERP as its own server, with OpenAPI docs at http://127.0.0.1:8001/docs
uv run uvicorn mock_erp.app:create_app --factory --port 8001
```

## Architecture

```mermaid
flowchart LR
    T[Ticket<br/>JSONL + email] --> M[Masking]
    M --> R[Router<br/>Haiku 5.5, keyword fallback]
    R --> C[Records + glossary<br/>data store, ontology]
    C --> G[Hard gates as code<br/>+ SHACL shapes]
    G -->|info, or a no-use verdict| A[Answer<br/>cited reply]
    G -->|write allowed| P[Preview card]
    G -->|blocked or needs judgement| E[Escalation<br/>named active person]
    R -->|out of scope| D[Decline]
    P --> H[Human approves] --> K[Commit check] --> ERP[(Mock ERP<br/>FastAPI + SQLite)]
    E --> ERP
    R -.->|every step, up to the decision| TR[Trace<br/>JSON + LangSmith]

    classDef model fill:#f1e8f6,stroke:#7a4a9a,stroke-width:2px,color:#1d2d31
    classDef rules fill:#e3f0f2,stroke:#0f6e7a,stroke-width:2px,color:#1d2d31
    classDef human fill:#faeeda,stroke:#a0651c,stroke-width:2px,color:#1d2d31
    classDef erp fill:#e6eef6,stroke:#456a94,stroke-width:2px,color:#1d2d31
    classDef code fill:#ffffff,stroke:#5c7a80,color:#1d2d31
    class R model
    class G,K rules
    class H,E human
    class ERP erp
    class T,M,C,A,P,D,TR code
```

Purple: the model reads. Teal: the rules decide. Orange: a human decides. Blue: the ERP. Purple, orange and blue mean the same in the Ticket Explorer.

| Layer     | What                                                                                                                                                                           | Where                      |
| --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------- |
| Data      | Typed records from `client_data/`, behind a `DataStore` interface (files today, a database later)                                                                              | `src/northstar/data/`      |
| Knowledge | Document registry (current versions only), glossary for ambiguous words, RDF ontology with inheritance (SLA and tier inherit, licences never), SHACL shapes for the hard rules | `src/northstar/knowledge/` |
| Rules     | Stability verdicts from the sensor log, approval authority and cover, sender trust, every gate as a pure function returning reason and source                                  | `src/northstar/rules/`     |
| AI        | Provider-neutral model interface (Anthropic, OpenAI, a fake for tests), masking, router with validated JSON output                                                             | `src/northstar/ai/`        |
| Actions   | Tool box (lookups, preview cards, approve, edit, commit check), pipeline, reply templates                                                                                      | `src/northstar/actions/`   |
| Mock ERP  | The 8 endpoints of Northstar's legacy ERP spec, accepts any technically valid write so the pilot's own checks are tested                                                       | `src/mock_erp/`            |
| Traces    | OpenTelemetry, GenAI attribute names, exporters for JSON per ticket and LangSmith                                                                                              | `src/northstar/tracing.py` |

The model only finds requests and IDs. Every number, check, approver and reply sentence comes from the data and the code. IDs the model makes up are dropped, and an adversarial model answer cannot unlock a gate (tested).

## Repository layout

```text
northstar-ops-pilot/
├── README.md
├── SCOPE_DOCUMENT.md            Deliverable 1
├── SCOPE_APPENDIX.md            Findings, trade-offs and design in full
├── CLIENT_BRIEF.md, ASSIGNMENT.md
├── pyproject.toml, uv.lock      uv project
├── .env.example                 Model, keys, LangSmith
├── mkdocs.yml                   API reference from the docstrings
├── .pre-commit-config.yaml      Ruff and file checks on every commit
├── app/
│   └── streamlit_app.py         Demo
├── .streamlit/config.toml       Demo theme
├── src/
│   ├── northstar/               The pilot package
│   │   ├── config.py            Paths, scenario date, limits, models
│   │   ├── tracing.py           OpenTelemetry, JSON and LangSmith export
│   │   ├── data/                Records and the data store
│   │   ├── knowledge/           Registry, glossary, ontology, SHACL
│   │   │   └── schema/          ontology.ttl, shapes.ttl
│   │   ├── rules/               Gates, stability, authority, sender trust
│   │   ├── ai/                  Model interface, masking, intake, router
│   │   └── actions/             Tools, ERP client, pipeline, replies
│   └── mock_erp/                Mock of the legacy ERP (FastAPI + SQLite)
├── eval/
│   ├── answer_key.json          Expected result per ticket
│   ├── run_eval.py              Eval over all 35 tickets
│   ├── results/                 Run 1, run 2, keyword-only, rerun of 17 Dec, test output
│   └── example_traces/          The 35 traces of the rerun of 17 Dec
├── tests/                       166 tests, one folder per package
├── docs/
│   ├── index.md, api/           MkDocs pages
│   └── img/                     Screenshots
├── client_data/                 Northstar's data, unchanged
└── presentation/                The course's assignment slides, unchanged
```

`runtime/` (traces, ERP database, latest eval) and `site/` (built docs) are created when you run things and are not in git.

## Known limits and next steps

- **Untrusted senders** are escalated only to the Compliance Officer (STF-114, EU, the only one), whatever the ticket's region. No write happens, so this costs speed, not safety. Next: also inform the regional Ops Team Lead.
- **Recall replacements** (1001): the data has no "return logged" field, so the card carries a note instead of a check. Next: block the commit until QA confirms the return.
- **Total credit per shipment** is not yet capped at the order value. Question for Finance: should it be a hard limit?
- **Sender domains** are matched by a word of the account name, because `accounts.csv` has no domain field. Next: the CRM contact list from IT (open question in the scope document).
- **Credit amounts** are always proposed at the order value from the data, never a figure from the ticket. Partial credits are set by the approver with "edit".
- **The stronger model** (Sonnet 5.5) is configured but not used in Phase 1, because replies are templates. Phase 2 candidate: drafting free-text replies, checked by the same output guard.
- **OpenAI** works through the same interface, but has no default models or prices, so its cost shows as unknown.
- **Data and ERP** are the supplied exports and a mock. Phase 2: real ERP integration and a database behind the existing `DataStore` interface.

## How this was built

Built with Claude Code (Anthropic's coding agent) as pair programmer: I did the scoping, decisions and review, Claude Code wrote most of the code and tests under that direction. Every stage ended with tests, a review and my go before the next one.
