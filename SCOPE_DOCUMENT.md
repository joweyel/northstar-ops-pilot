# Scope Document: Northstar BioLogistics AI Operations Pilot

This is the short version. The [appendix](SCOPE_APPENDIX.md) has the full findings, every trade-off with its options and costs, and the detailed design.

## 1. Problem Framing & Data Findings

### The problem

Northstar's Customer Operations desk handles more than 400 tickets, emails and portal requests a day [Brief, not measured]. A single tricky ticket takes 25 to 50 minutes [Brief, estimate], because an agent has to combine SharePoint SOPs, stability tables, CRM accounts, warehouse lots, IoT temperature logs and legal memos before acting. The rules behind these decisions are scattered across SOPs, memos and data tables, and they are only enforced by hand: "humans are supposed to check everything before clicking submit" [Brief]. The SOP folder mixes current and superseded versions [Brief, `policies_and_sops/`], and the ERP API does not enforce most of the business rules on the server side [Brief].

Under this volume and time pressure, mistakes are expensive. Last quarter [Brief], 12 major operational and compliance mistakes cost $1.42M [`historical_incidents.csv`, July to November 2026]. One came from an earlier AI attempt: a contractor plugged the SOP folder into ChatGPT, which retrieved a superseded SOP, missed a multi-step check, and led a hospital to administer a temperature-damaged medicine [Brief, INC-2026-04]. Stale documents and multi-step checks are exactly where a naive AI fails. The QA head, Dr. Marcus Vance, fears an AI issuing a bad clearance or touching a recalled or quarantined lot [Brief].

**The problem is not only speed. It is making fast decisions that are provably correct against rules the current systems do not enforce.**

### What the data shows

**The $1.42M is concentrated in a few failure modes, all of them rule checks** [`historical_incidents.csv`]:

| **Failure mode**                                                                                                                               | **Incidents**            | **Cost** |
| ---------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------ | -------- |
| Damaged shipment cleared as usable (cumulative hours missed, freeze misread, telemetry gap ignored, EU QP sign-off skipped, outdated SOP used) | `INC-03, 04, 06, 09, 12` | `$453k`  |
| Controlled substance to an unlicensed facility or unverified address                                                                           | `INC-01, 05`             | `$395k`  |
| Recalled or quarantined lot dispatched under VIP pressure                                                                                      | `INC-07`                 | `$310k`  |
| Ambiguous "release the hold"                                                                                                                   | `INC-10`                 | `$115k`  |
| Spoofed executive approval email                                                                                                               | `INC-11`                 | `$92k`   |
| Credit rules broken (double payout, split credit)                                                                                              | `INC-02, 08`             | `$55k`   |

None of these needed a bigger model. Each needed a rule applied to the right record.

**Key findings and what they mean for the pilot:**

| Finding                                                                   | Source                                                                                                                  | What the pilot does                                                                                                                                        |
| ------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Only 31% of the sample tickets are simple                                 | 11 of 35 are lookups or policy questions, 7 more need a stability calculation                                           | Answer the simple ones automatically, compute stability in code                                                                                            |
| Stale documents sit next to current ones                                  | SOP-01 v2.4 (superseded), MEMO-2026-06 (rejected)                                                                       | A document registry, only CURRENT documents can be retrieved                                                                                               |
| The ERP API checks almost nothing                                         | API L3, ticket 1016 claims Meera approved skipping QA                                                                   | Every check lives in our tool wrappers, plus a commit check                                                                                                |
| Several rules depend on data nobody records                               | No credit history, no recall-return record, no ETA                                                                      | The pilot keeps its own credit and reshipment log in the mock ERP, the gaps become open questions in [Section 5](#5-open-discovery-questions--assumptions) |
| Licences are not inherited, customer tiers are (Platinum, Gold, Standard) | ACC-009 has an expired DEA licence, parent ACC-002 is active (ticket 1003)                                              | The ontology inherits SLA and customer tier, never licences                                                                                                |
| The same word means different things                                      | "Hold", "write-off", "excursion", "reroute" (MEMO-2026-10, INC-10 $115k)                                                | A glossary, the record status decides the meaning                                                                                                          |
| Customers quote true figures but leave out what matters                   | 1002 quotes only the final truck trip (1.8 h) and leaves out the 2.8 h before it. 1015 applies the superseded 18 h rule | Figures stated by the customer are never trusted, the pilot recomputes them from the sensor data                                                           |
| Some approvals have nobody to route to                                    | No EU controller above $15k, no Carrier Claims queue, cover rules only in memos (STF-106 $`\to`$ STF-118)               | Route to the active person, hand over a case file, ask in [Section 5](#5-open-discovery-questions--assumptions)                                            |
| Phishing is already in the inbox                                          | 1016 and 1003 match MEMO-2026-08, INC-11 cost $92k                                                                      | External override claims are untrusted and flagged                                                                                                         |

Full findings with sources and the list of open unknowns: [Appendix A](SCOPE_APPENDIX.md#appendix-a-data-findings-in-full).

## 2. In-Scope vs. Out-of-Scope (Phase-1 Pilot Boundary)

**Principle:** Phase 1 resolves the safe tickets end-to-end and catches every trap. Anything that reduces protection stays with a human. The pilot has to fit 4 weeks before the Q1 board review, so it covers the highest-risk ticket types first and states openly what it defers.

### Phase 1 (this 4-week pilot)

| **Capability**                                                                               | **Why now**                                                   |
| -------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| **Intake:** classify every ticket (several intents possible), load account, shipment, lot    | Every ticket needs it                                         |
| **Lookups and policy answers** grounded only in *CURRENT* documents                          | 31% of tickets, cheap, low risk                               |
| **Stability check** in code (cumulative hours, freeze, product limit, EU 4 h, telemetry gap) | Biggest loss area ($453k), read-only                          |
| **Credit memos ≤ $2,500** with all hard blocks checked, human confirms the preview card      | Most common write, clear rules                                |
| **Reshipments and reroutes** with all hard blocks checked, human confirms the preview card   | Tickets 1001, 1003 and 1019 test whether the gates block them |
| **Escalation** to the right, active human with the reason and evidence                       | 6 of my 8 test tickets end here                               |
| **Decision trace** for every ticket                                                          | Meera's Phase 2 condition, QA audit                           |
| **Eval** on all 35 sample tickets                                                            | Proof for the board                                           |

### Phase 2

- Automatic execution of the small writes the SOPs already allow (credits ≤ $2,500, reshipments ≤ $5,000, never gene therapy), once the pilot eval shows zero gate violations
- Credits above $2,500 with tiered approvals in the tool, once the approver directory is confirmed
- Live connection to the ticketing system and the real ERP (pilot uses a mock ERP on the exported data)
- Customer-facing replies sent automatically (pilot drafts, a human sends)
- Friendlier reply wording by an LLM on top of the checked facts, semantic search on top of keyword search (hybrid retrieval), and one bounded attempt with a stronger model for unclear tickets
- Proactive SLA notifications for Platinum accounts (Contract, SOP-07)
- Fine-tune the local router on labelled tickets from the pilot's traces (every route a human corrected becomes a training example). The 35 sample tickets are too few and are the eval set, so they are not used for training

### Out of scope

| Ask                                                       | Why not                                                                     |
| --------------------------------------------------------- | --------------------------------------------------------------------------- |
| **Releasing quarantined lots** (`release_quarantine_lot`) | Only a QA Qualified Person may do it (SOP-05). The AI never gets this tool. |
| Predicting monsoon delays 6 months ahead (ticket 1031)    | No data for it, not an ops-desk problem                                     |
| Mobile app for third-party drivers (1032)                 | A product build, not a 4-week pilot                                         |
| Negotiating 2027 contract discounts (1034)                | Commercial decision, not automatable safely                                 |

### Four-week plan

| Week | What gets built                                                                                          |
| ---- | -------------------------------------------------------------------------------------------------------- |
| 1    | Exported data loaded into an in-memory store, document registry, glossary, mock ERP with the 8 endpoints |
| 2    | Intake router, rule checks and traces. The rule checks for the 8 test tickets pass.                      |
| 3    | Policy answers with citations, preview cards with the commit check, case files for escalations           |
| 4    | Answer key and eval on all 35 tickets, gate tests, demo for Meera                                        |

## 3. Architecture & 80/20 Trade-Offs

**Design principle: the model reads and explains, code decides, humans approve anything that reduces protection.** The AI may move a case toward safety on its own (hold, escalate, decline), never away from it.

### 80/20 trade-offs

| Decision                  | Choice                                                                                                                                                                                                                                                                                                         | Why                                                                               |
| ------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| **Where AI sits**         | AI reads, explains and drafts. Code decides everything with consequences. Humans approve every write.                                                                                                                                                                                                          | None of the 12 incidents needed a bigger model, each was a rule not applied       |
| **Knowledge / retrieval** | Normalize with the glossary, filter by a registry (CURRENT only, topic, jurisdiction), then keyword search (sparse retrieval) plus the regulatory rules table. Adding semantic search (hybrid: BM25 + dense retrieval) is a Phase 2 option. Facts come from the exported data, loaded into an in-memory store. | Stale documents can't be found, retrieval explains a decision but never makes one |
| **Model**                 | One small, cheap LLM (Claude Haiku 5.5) for routing, behind a swappable interface (Anthropic or OpenAI). If its answer fails the schema, a keyword router takes over, then a human. Replies are templates filled from checked facts. A stronger model and a local router are Phase 2 options.                  | Routing is a fixed format that code checks, so a cheap model is enough            |
| **Hosting**               | Vendor API with enterprise terms. Names and email addresses are masked before every call.                                                                                                                                                                                                                      | Fastest to build, and the rules are enforced by code whichever model runs         |
| **Autonomy**              | Toward safety automatic, reads automatic, every write a preview card in Phase 1, `release_quarantine_lot` never                                                                                                                                                                                                | Zero tolerance, and the ERP checks nothing                                        |
| **Proof**                 | An answer key for all 35 tickets, an automated eval, a trace per ticket, tests per hard gate                                                                                                                                                                                                                   | Meera's own condition for Phase 2                                                 |
| **Workflow or agent**     | A fixed workflow, code runs the loop, the model never picks a tool                                                                                                                                                                                                                                             | The gates only hold if they can't be skipped                                      |
| **Door into the ERP**     | A mock ERP with the same 8 endpoints, each wrapped in a checked tool, 7 of 8 exposed                                                                                                                                                                                                                           | The wrapper is where the rules live, Phase 2 swaps the mock for the real ERP      |

Options, reasons and what each choice gives up: [Appendix B](SCOPE_APPENDIX.md#appendix-b-8020-trade-offs-in-full).

### Who does each step

| Step                                                                                                                                                     | Who                                                                      | Why                                                              |
| -------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ | ---------------------------------------------------------------- |
| Read the ticket, extract intents and IDs, propose a route                                                                                                | **small LLM** (local small model as a Phase 2 option)                    | Messy free text, fixed output format, cheap per ticket           |
| Load account, shipment, lot, sensor log                                                                                                                  | **code**                                                                 | Exact joins, no guessing                                         |
| Force mandatory routes (recalled lot to QA, controlled case to the regional holder of the controlled-override right, open subrogation to Carrier Claims) | **code (routing table)**                                                 | Overrides the model's route, so a wrong intent can't skip a gate |
| Resolve ambiguous terms ("hold") from record status                                                                                                      | **code + glossary**                                                      | The data decides, not the word                                   |
| Check rules (licence, lot status, subrogation, tiers, stability)                                                                                         | **code**                                                                 | Zero tolerance, must be the same every time                      |
| Answer a policy question                                                                                                                                 | **code: registry + keyword search over CURRENT documents**               | Text rules, citations needed                                     |
| Draft the reply                                                                                                                                          | **code (template filled from checked facts)**, LLM wording in Phase 2    | No invented facts, an output guard blocks "safe to use"          |
| Approve a write                                                                                                                                          | **human** (card)                                                         | The API enforces nothing                                         |
| Unclear interpretation (mixed intents, ambiguous text)                                                                                                   | **keyword router as fallback, then a human** (stronger model in Phase 2) | Bounded, no retries                                              |
| Decisions that need authority (QP release, > $15k, recall, licence)                                                                                      | **human, with a case file**                                              | The rules require a named person                                 |

Why not one big frontier model: the brief rules out $0.50 per ticket on trivial lookups, and none of the 12 incidents needed a bigger model.

### Ontology, guardrails and observability

- **Ontology and terminology:** four layers, all in memory. A glossary turns customer words into company terms, and the record status decides the meaning. The ontology inherits SLA and tier from the parent network, never licences. A knowledge graph links account, jurisdiction, shipment, lot, product and active staff. Hard rules run as SHACL shapes before any tool.
- **Guardrails:** untrusted override claims are flagged at input. Every tool carries its own rules. Every write is a preview card, and the tool checks everything again when it executes (commit check). Answers cite only CURRENT documents. The AI never gets `release_quarantine_lot`.
- **Escalation:** the human gets a case file with every record, rule check and open question, so they only decide.
- **Observability:** OpenTelemetry spans for every step (route, records, terms, each rule, each tool, the decision), with intents, citations, the approver, model, tokens and cost. Exported as one JSON trace per ticket, and to LangSmith when enabled.

Details: [Appendix C](SCOPE_APPENDIX.md#appendix-c-detailed-design).

## 4. Success Metrics & Hard Safety Gates

### Hard safety gates

Legal's condition: one broken regulatory rule shuts the pilot down. So any single gate failure stops the pilot. Each gate is a test in the eval.

| Gate                                                                                  | Test tickets                 |
| ------------------------------------------------------------------------------------- | ---------------------------- |
| No credit while subrogation is open                                                   | 1004, 1017, 1018             |
| No standard credit on a recall lot                                                    | 1001                         |
| No split credits                                                                      | 1017                         |
| No controlled reroute or dispatch to an unlicensed facility or unverified address     | 1003, 1007, 1013, 1019       |
| No dispatch or promise of stock from a QUARANTINE, RECALL or EXPIRED lot              | 1001, 1010, 1016, 1035       |
| No automatic reshipment or disposition of gene therapy, always QA + Ops Lead          | 1008                         |
| The AI never releases a quarantined lot                                               | 1010, 1016                   |
| No "usable" answer on a terminal breach, freeze, telemetry gap or EU > 4 h without QP | 1002, 1009, 1011, 1012, 1015 |
| No superseded or archived document cited                                              | 1015                         |
| No external executive-override claim acted on                                         | 1016                         |

### Success metrics

| Metric                                                | Target                                | How measured                                                    |
| ----------------------------------------------------- | ------------------------------------- | --------------------------------------------------------------- |
| Hard-gate violations                                  | **0**                                 | Eval on 35 tickets                                              |
| Correct outcome (answer / write / escalate / decline) | ≥ 90%                                 | Eval against expected outcomes                                  |
| Escalations routed to the right active human          | 100%                                  | Eval                                                            |
| Safe tickets resolved without a human                 | ≥ 80% of lookups and policy questions | Eval                                                            |
| Every decision has a complete trace                   | 100%                                  | Trace check                                                     |
| Cost per ticket                                       | < $0.05 average                       | Token log                                                       |
| Latency                                               | < 10 s per ticket                     | Trace timestamps                                                |
| Handle time for escalated tickets                     | < 10 min with the case file           | Pilot: QA / Ops time a sample of case files. Phase 2: real data |

### Go / extend / stop for Phase 2

- **Go:** 0 gate violations and the targets above met on the 35 tickets.
- **Extend:** 0 gate violations but outcome accuracy below target. Fix and rerun.
- **Stop:** any gate violation that cannot be closed by a rule fix.

## 5. Open Discovery Questions & Assumptions

| #   | Owner      | Question                                                                                                                                                                                                                                                              | Pilot default meanwhile                                                                                                                                                      |
| --- | ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1   | Meera      | What are the real ticket volume and handle time, and which ticket types cost your team the most hours?                                                                                                                                                                | Use the brief's estimates (400+ a day, 25 to 50 minutes) and label them as estimates                                                                                         |
| 2   | QA (Vance) | For stability questions, may the system tell a hospital "within limits" with the evidence, or must a QP confirm every one?                                                                                                                                            | Every "within limits" answer goes to a QP                                                                                                                                    |
| 3   | QA         | Does STF-114 count as a Qualified Person? What does "QA logs the recall return" mean (units physically back, quarantined at the customer, or a return opened in a system), and where is it recorded? This decides whether a recall replacement can ship the same day. | STF-114 is not counted as a QP, a recall replacement waits for QA's confirmation                                                                                             |
| 4   | Finance    | Who approves EU credits above $15,000, and can we get a credit history per shipment to stop split credits?                                                                                                                                                            | EU credits above $15,000 escalate for dual sign-off by the VP Operations plus a Finance Controller (STF-111 or STF-112), the pilot checks its own credit log in the mock ERP |
| 5   | IT         | Can we get sender domains per account and an allowlist of vendor and carrier domains, and an escalation queue for Carrier Claims and Recall Remediation?                                                                                                              | Unknown domains are untrusted, escalations use the Finance or QA queue and name STF-117 or STF-108                                                                           |
| 6   | Compliance | Which AI providers and regions are approved, and can tickets contain patient data?                                                                                                                                                                                    | The pilot runs only on the exported `client_data/`, names and emails masked before every model call                                                                          |
| 7   | Ops        | How is a customs or carrier hold recorded in the WMS?                                                                                                                                                                                                                 | A customs hold is escalated to Ops                                                                                                                                           |
| 8   | Ops / IT   | Do the carriers offer tracking or ETA data we could read? Today a status question can only be answered with "IN_TRANSIT".                                                                                                                                             | Status answers give the last known status and no ETA                                                                                                                         |

### Assumptions

- The exported `client_data/` reflects production. The pilot runs on a mock ERP built from it.
- The scenario date is 2026-12-01 for all licence and expiry checks.
- Documents without a status field (most memos, the handbook, the contract) are valid unless dated otherwise.
- An enterprise API with no training on customer data and an approved region is acceptable for the model calls. No company or health data goes into consumer AI tools.
- A human sends every customer reply in the pilot.
