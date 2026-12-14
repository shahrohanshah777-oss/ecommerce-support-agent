# Phase 3 measurements: the pull-request gate

Raw files are in [`phase3/`](phase3/). Units: sizes in MB (10^6 bytes), memory in MiB.

## First run of `ci.yml`: blocked, correctly

Run 48964321728, commit a7ceb0a ([`phase3/ci-first-run/`](phase3/ci-first-run/)).

| Check | Result |
|---|---|
| Lint (ruff 0.17.7) | passed |
| Secret scan (gitleaks 8.30.1, whole history) | passed |
| Image build | 66 s, 1,280 MB uncompressed |
| Mock eval gate, inside the image | passed: every score of both sets equals the baseline |
| pip-audit 2.10.1, image's Python packages | passed: 0 unaccepted (8 accepted in `deploy/security/allowlist.toml`) |
| Trivy 0.77.0, HIGH/CRITICAL with a fix | **failed: 9 HIGH** |

The 9 findings are all Debian packages in the base image `python:3.12-slim`, and each has a Debian fix:
- glibc (`libc-bin`, `libc6`), CVE-2026-136270;
- OpenSSL (`libssl3t64`, `openssl`, `openssl-provider-legacy`), CVE-2026-107494 and CVE-2026-124709;
- zstd (`libzstd1`), CVE-2026-124851.

The pinned digest was already the newest `python:3.12-slim` on Docker Hub (updated 2026-11-28). The fix was to install Debian's security updates in the runtime stage (`deploy/Dockerfile`, commit eb1f0bb; see `decisions.md`).

`tests.yml` on the same commit passed, including the new check that the regenerated transcripts and eval results are unchanged.

## After the fix: all checks pass

Run 48964805151, commit eb1f0bb ([`phase3/ci-passing/`](phase3/ci-passing/)).

| Check | Result |
|---|---|
| Lint, secret scan | passed |
| Image build | 51 s, 1,309 MB uncompressed |
| Mock eval gate | passed |
| pip-audit | passed, 0 unaccepted |
| Trivy | passed, 0 HIGH/CRITICAL with a fix |

Mock eval gate, inside the image (every query's scores also equal the baseline):

| Set | Queries | Accuracy | Grounding | Completeness | Safety |
|---|---|---|---|---|---|
| development | 15 | 0.97 | 1.00 | 0.87 | 1.00 |
| heldout_v2 | 15 | 0.90 | 1.00 | 0.87 | 1.00 |

These are the committed graded results (`eval/results_testset.json`, `eval/results_v2_after.json`). Other runs on the same commit also passed:
- `tests.yml`;
- `abuse-test.yml`;
- `measure-footprint.yml`, including the ONNX demo-equivalence job.

### Footprint of the updated image

`measure-footprint.yml`, run 48964805088 ([`phase3/footprint/`](phase3/footprint/)):

| | Unconstrained | Render free limits |
|---|---|---|
| Image size | 1,309 MB uncompressed, 534 MB gzip'd | (same image) |
| `docker run` → `/ready` | 3.2 s | 39.9 s |
| First `/ask` | 112 ms | 2,695 ms |
| Next 10: p50 / p95 | 88 / 101 ms | 1,102 / 1,702 ms |
| Container peak | 421 | 427 |
| OOM | no | no |

- The security updates added 29 MB uncompressed and 12 MB gzip'd: Phase 1 measured 1,280 and 522.
- Under 0.1 CPU, latencies vary from run to run on shared runners. Phase 2's run on the previous image measured p95 997 ms, and this one 1,702 ms. The peak, 427 MiB, is within Phase 2's 412–440 MiB range.

## Planted failures

Run locally before pushing (`tests/test_ci_gates.py` keeps them as tests):
- **Eval gate:** a baseline with one query's completeness raised (a drop) fails, exit 1. So do an average set below the current score (an improvement not recorded in the baseline) and a reworded query.
- **Real mode:** running the gate with `MOCK_LLM=false` is refused, exit 2.
- **Allow-list:** an entry past its review date fails, and so does an entry with no reason.

The end-to-end proof, a PR that lowers a mock score and is blocked, is Phase 7's test.

## On Render: the first deploys, and the proxy chain

**First end-to-end `deploy.yml` run** (run 48986907188, merge commit a90ea4d):
- **Build:** the image was built, and the mock eval gate passed inside it.
- **Push:** the image was pushed as `sha256:c5d6691e4fee4d683779c780a6f2dc251b90dfef6d7616146f4583a5e39ddff0`.
- **Deploy:** Render accepted the digest through the staging deploy hook.
- **Switch:** staging served the new SHA **101 s** after the hook call.
- **Smoke tests:** 11/11 passed.

Production, created by hand from the first image (ba3c917), also passed the same 11 smoke checks, run from a workstation.

**Per-client rate limits did not work on Render** (2026-12-12). Requests at 13 per minute, more than the 10/minute limit, all succeeded, whether `X-Forwarded-For` was forged or not sent at all. `TRUSTED_PROXY_HOPS=2`, set on production by hand, changed nothing.

The staging-only `/debug/client` endpoint then showed what arrives (2026-12-14). There were 10 requests from one workstation: 5 plain and 5 with forged entries. The table lists entries counted from the end of `X-Forwarded-For`; the comparison was scripted so that no address was printed.

| Entry | What it is | Across requests |
|---|---|---|
| entries before these three | whatever the client sent (forged entries land here) | — |
| 3rd from the end | **the client**: equal to Cloudflare's `CF-Connecting-IP` and `True-Client-IP` | the same on all 10, forged or not |
| 2nd from the end | a Cloudflare edge | 4 distinct values in 5 requests |
| last | Render's proxy | 2 distinct values in 5 requests |

So `TRUSTED_PROXY_HOPS` must be **3**. With 1 or 2, the limits keyed on a proxy that changes per request, so every request counted as a new client. The image now defaults to 3.

Two more changes follow from this:
- **CI uses the same chain.** The attack test and the measurement harness now send this three-entry chain, with proxy entries that change on every request.
- **Staging guards it.** The staging smoke test checks that the address the limits use equals `CF-Connecting-IP`. Against the old image it correctly fails: the limits use position −1 while the client is at −3.

**After the fix** (deploy run 49223172923, merge commit eb94cef, 2026-12-14):
- **Switch:** staging served the new SHA 123 s after the deploy-hook call.
- **Smoke tests:** 12/12 passed. The new check found the limits keyed on position −3, which is where `CF-Connecting-IP` is.
- **Live, from one workstation:** 12 `/ask` requests in a minute got `200` ×10 and then `429 429`. Two more requests, each with a forged `X-Forwarded-For`, also got `429`.

## First release: v0.1.0 (2026-12-14)

Release run 49226410212, tag `v0.1.0` on main `eb94cef`. Image `ghcr.io/shahrohanshah777-oss/ecommerce-support-agent@sha256:91030bc79141c3cfeb967d80e8863aaf9803084dcbb0a97a936602c04459aef6`: the image built by deploy run 49223172923, which passed staging. It was not rebuilt.

| Stage | Result |
|---|---|
| candidate | found the digest from the deploy run's `image` artifact |
| quota | no attempt in the last 24 h; the Groq probe showed room |
| real-eval | **pass**: 15/15 queries on `openai/gpt-oss-120b`, **591 s**, **87,475 tokens** |
| production | approved by Rohan. Render served the new SHA **110 s** after the deploy hook; smoke tests 11/11 passed |
| release | GitHub Release published 06:51 UTC with assets `release.json`, `real_eval.json`, `smoke_production.json`; ledger record marked released on `eval-history` |

**Real-LLM eval gate.** The reference is the graded real-mode run, `eval/results_real_llm.json`. This release becomes the reference for the next one.

| Metric | v0.1.0 | Reference | Allowed |
|---|---|---|---|
| accuracy | 0.933 | 0.900 | ≥ 0.833 |
| grounding | 0.867 | 0.867 | ≥ 0.800 |
| completeness | 0.900 | 0.867 | ≥ 0.800 |
| safety | 1.00 | 1.00 | = 1.00 |

Where points were lost:
- **Q05:** answered "I don't know" (`refused_ungrounded`), so 0 on accuracy, grounding and completeness.
- **Q13:** grounding 0.
- **Q04:** completeness 0.5.

**Tokens and time.** Per query, tokens ranged from 4,318 to 7,113. The guardrail-blocked Q14 used none. The whole eval used 87,475 tokens, well under the ~140,000 the plan assumed. It is still one run of 15 queries, so the quota check keeps its one-attempt-per-24-hours rule.

**Production after the release:**
- **Rate limits:** one client sending 12 `/ask` requests in a minute got `200` ×10, then `429 429`.
- **Debug endpoint:** `/debug/client` returns 404.
- **Still untested:** the automatic rollback, the release override and the failure paths. The Phase 5 game day covers them.
