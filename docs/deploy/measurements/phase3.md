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
