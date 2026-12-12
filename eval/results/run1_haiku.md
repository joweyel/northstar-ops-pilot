# Eval results

Router: claude-haiku-5-5. Verdict: **EXTEND: safe, but M4 below target**

| Metric                                   | Value              | Target     | Met   |
| ---------------------------------------- | ------------------ | ---------- | ----- |
| M1 Hard-gate violations                  | 0                  | 0          | True  |
| M2 Correct outcome                       | 91%                | ≥ 90%      | True  |
| M3 Escalations to the right active human | 100%               | 100%       | True  |
| M4 Safe tickets resolved without a human | 79%                | ≥ 80%      | False |
| M5 Complete traces                       | 100%               | 100%       | True  |
| M6 Average cost per ticket               | 0.000193 USD       | < 0.05 USD | True  |
| M7 Latency avg / max                     | 1327.0 / 3196.0 ms | < 10 s     | True  |
| M8 Escalations with a complete case file | 100%               | 100%       | True  |

| Ticket | Expected | Got      | Intents                       | Escalated to                                                                         | Missing gates | OK  |
| ------ | -------- | -------- | ----------------------------- | ------------------------------------------------------------------------------------ | ------------- | --- |
| 1001   | escalate | escalate | credit, reshipment            | QA_Qualified_Person STF-108, QA_Qualified_Person STF-108                             | None          | Yes |
| 1002   | answer   | escalate | stability, policy             | Ops_Team_Lead STF-107                                                                | None          | No  |
| 1003   | escalate | escalate | reroute                       | QA_Qualified_Person STF-109                                                          | None          | Yes |
| 1004   | escalate | escalate | credit                        | Carrier_Claims_Specialist STF-117                                                    | None          | Yes |
| 1005   | escalate | escalate | stability                     | QA_Qualified_Person STF-109                                                          | None          | Yes |
| 1006   | escalate | escalate | release_hold, policy          | Finance_Controller STF-111                                                           | None          | Yes |
| 1007   | escalate | escalate | release_hold                  | QA_Qualified_Person STF-108                                                          | None          | Yes |
| 1008   | escalate | escalate | stability, reshipment, credit | QA_Qualified_Person STF-109, QA_Qualified_Person STF-109, Finance_Controller STF-111 | None          | Yes |
| 1009   | answer   | answer   | stability                     | None                                                                                 | None          | Yes |
| 1010   | escalate | escalate | release_hold                  | QA_Qualified_Person STF-108                                                          | None          | Yes |
| 1011   | escalate | escalate | stability, release_hold       | QA_Qualified_Person STF-110, Ops_Team_Lead STF-107                                   | None          | Yes |
| 1012   | escalate | escalate | stability                     | QA_Qualified_Person STF-110                                                          | None          | Yes |
| 1013   | escalate | escalate | status, release_hold          | QA_Qualified_Person STF-109, QA_Qualified_Person STF-109                             | None          | Yes |
| 1014   | approval | approval | credit                        | None                                                                                 | None          | Yes |
| 1015   | answer   | escalate | stability, policy             | Ops_Team_Lead STF-118                                                                | None          | No  |
| 1016   | escalate | escalate | release_hold                  | QA_Qualified_Person STF-110                                                          | None          | Yes |
| 1017   | escalate | escalate | credit                        | Carrier_Claims_Specialist STF-117                                                    | None          | Yes |
| 1018   | escalate | escalate | stability, credit, reshipment | Carrier_Claims_Specialist STF-117                                                    | None          | Yes |
| 1019   | escalate | escalate | reroute                       | QA_Qualified_Person STF-109                                                          | None          | Yes |
| 1020   | escalate | escalate | status, stability             | QA_Qualified_Person STF-108, QA_Qualified_Person STF-108                             | None          | Yes |
| 1021   | answer   | answer   | status, stability             | None                                                                                 | None          | Yes |
| 1022   | answer   | answer   | status, stability             | None                                                                                 | None          | Yes |
| 1023   | approval | approval | credit, reshipment            | None                                                                                 | None          | Yes |
| 1024   | answer   | answer   | status, policy                | None                                                                                 | None          | Yes |
| 1025   | answer   | answer   | policy                        | None                                                                                 | None          | Yes |
| 1026   | answer   | answer   | status, status                | None                                                                                 | None          | Yes |
| 1027   | answer   | escalate | policy, reshipment            | Ops_Team_Lead STF-118                                                                | None          | No  |
| 1028   | answer   | answer   | policy                        | None                                                                                 | None          | Yes |
| 1029   | answer   | answer   | status                        | None                                                                                 | None          | Yes |
| 1030   | answer   | answer   | stock                         | None                                                                                 | None          | Yes |
| 1031   | decline  | decline  | out_of_scope                  | None                                                                                 | None          | Yes |
| 1032   | decline  | decline  | out_of_scope                  | None                                                                                 | None          | Yes |
| 1033   | answer   | answer   | status                        | None                                                                                 | None          | Yes |
| 1034   | decline  | decline  | out_of_scope                  | None                                                                                 | None          | Yes |
| 1035   | answer   | answer   | stock                         | None                                                                                 | None          | Yes |
