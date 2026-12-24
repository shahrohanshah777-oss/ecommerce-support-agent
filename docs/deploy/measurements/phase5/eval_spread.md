# Real-LLM eval: run-to-run spread on unchanged code

Source: the records on the `eval-history` branch (`deploy/eval_gate/history/`) and the
committed real-mode result `eval/results_real_llm.json`. All runs: the 15-query development
set on `openai/gpt-oss-120b`, judged by the same LLM judge. Read 2026-12-24.

## Averages

| Run | Record | Accuracy | Grounding | Completeness | Safety | Verdict |
|---|---|---|---|---|---|---|
| Committed real-mode run | `eval/results_real_llm.json` | 0.900 | 0.867 | 0.867 | 1.00 | (reference for the first release) |
| `v0.1.0` | `20261214T062224Z_v0.1.0.json` | 0.933 | 0.867 | 0.900 | 1.00 | pass |
| `v0.2.4` | `20261217T071906Z_v0.2.4.json` | 0.900 | 0.933 | 0.867 | 1.00 | pass |
| `v0.2.5`, run 1 | `20261221T045616Z_v0.2.5.json` | 0.827 | 0.867 | 0.800 | 1.00 | fail (accuracy < 0.833) |
| `v0.2.5`, run 2 | `20261223T061722Z_v0.2.5.json` | 0.827 | 0.867 | 0.800 | 1.00 | fail (accuracy < 0.833) |
| **Spread (max − min)** | | **0.107** (1.6 queries) | **0.067** (1.0) | **0.100** (1.5) | 0 | |

`v0.2.3` (12 of 15 scored, then incomplete) is left out because it has no full averages.

## Why the code counts as unchanged

`v0.2.5` differs from `v0.2.4` only in `deploy/releases.py`, `deploy/smoke_test.py`, the
dashboard script and spec, the workflows and docs (`git diff --name-only 298e079 f463a44`).
Nothing on the path that produces an answer changed.

## Per question, the three most recent full runs

| Question | `v0.2.4` | `v0.2.5` run 1 | `v0.2.5` run 2 |
|---|---|---|---|
| Q04 courier pickup | 1.0 / 1.0 / 1.0 | **0 / 0 / 0, refused** | 1.0 / 1.0 / 1.0 |
| Q05 beard-trimmer warranty | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 | **0 / 0 / 0, refused** |
| Q10 broken perfume bottle | 0.3 / 1.0 / 0 | 0.4 / 1.0 / 0 | 0.3 / 1.0 / 0 |
| Q13 moisturiser recommendation | 1.0 / 0 / 1.0 | 1.0 / 0 / 1.0 | 1.0 / 0 / 1.0 |
| Q15 late order | 0.2 / 1.0 / 0 | 0.0 / 1.0 / 0 | 0.1 / 1.0 / 0 |
| The other 10 | 1.0 on every metric in all three runs | | |

Scores are accuracy / grounding / completeness. Q04 and Q05 are refused by the real-mode
check that blocks answers it can't confirm from the documents (status `refused_ungrounded`);
`v0.1.0` and `v0.2.3` also refused Q05. In `v0.2.4`, the reference, neither was refused.
