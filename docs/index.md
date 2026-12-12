# Northstar Ops Pilot

API reference for the Phase 1 operations support pilot of Northstar BioLogistics. It is generated from the NumPy docstrings in the code. The project overview, results and setup are in the repository's `README.md`, the reasoning behind the design in `SCOPE_DOCUMENT.md`.

## How a ticket flows through the package

| Step                                            | Module                                                  |
| ----------------------------------------------- | ------------------------------------------------------- |
| Read tickets and emails                         | `northstar.ai.intake`                                   |
| Mask names, emails and phone numbers            | `northstar.ai.masking`                                  |
| Find requests and IDs (model, keyword fallback) | `northstar.ai.router`, `northstar.ai.llm`               |
| Load records                                    | `northstar.data.store`                                  |
| Resolve ambiguous words, inheritance, SHACL     | `northstar.knowledge`                                   |
| Hard rules, stability, authority, sender trust  | `northstar.rules`                                       |
| Preview cards, approval, commit check           | `northstar.actions.tools`                               |
| Pipeline, case file, reply                      | `northstar.actions.workflow`, `northstar.actions.reply` |
| Mock of the legacy ERP                          | `mock_erp`                                              |
| Traces                                          | `northstar.tracing`                                     |

## Build these docs

```bash
uv run mkdocs serve    # live preview at http://127.0.0.1:8000
uv run mkdocs build    # static site in site/
```
