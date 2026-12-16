# History rewrites (2026-12-14 and 2026-12-16)

Rohan rewrote this repository's history twice:
- **2026-12-14:** removed a trailer line from the messages of 19 commits of the original project (2026-10-30 to 2026-11-01).
- **2026-12-16:** removed one line from the top of `README.md` in the older versions of that file (2026-10-30 to 2026-12-16). The current `README.md` was already without it.

**What stayed the same:** every commit's author, date and subject, and every file except that `README.md` line. Both rewrites were checked commit by commit before the push, every commit was kept (including the merges and one `README` commit that is now empty), and the latest `main` has exactly the same files as before.

**What changed:** because each commit's ID depends on its parent's, every later commit has a new ID too.
- Commit IDs quoted in documents, measurements and release records refer to the IDs of their time. The table maps them to the current ones.
- Image **digests** don't change. They are what deploys and rollbacks use, so every recorded digest still identifies the same image.
- Images are tagged in GHCR with the commit ID they were built from. `v0.1.0` in production reports its original commit ID `eb94cef` until the next release, and the `eval-history` ledger records keep the commit IDs of their time.
- The tags `v0.1.0` to `v0.2.3` were moved to the rewritten commits. Each has the same files as before, apart from that `README.md` line.

| Date | Before 2026-12-14 | Before 2026-12-16 | Current | Subject |
|---|---|---|---|---|
| 2026-10-30 | `1d49248` | `9e5c2d0` | `9e5c2d0` | Phase 3: RAG core - chunking, ChromaDB, grounded generation, P/R (Tasks 3-5) |
| 2026-10-30 | `1fb7642` | `b2451b7` | `b2451b7` | Phase 1: deterministic MockLLM for CrewAI (ReAct, offline) |
| 2026-10-30 | `38f2674` | `9490ec9` | `9490ec9` | Add GitHub Actions CI: tests + all demos on Ubuntu, Python 3.12, MOCK_LLM |
| 2026-10-30 | `3b6f395` | `2157b7d` | `a928256` | README: quick start, task-to-evidence index, acceptance checklist, known limitations |
| 2026-10-30 | `4595a04` | `bde8983` | `bde8983` | Phase 5: session memory, guardrails, request pipeline (Tasks 8, 10) |
| 2026-10-30 | `4d53b2d` | `6aaecde` | `dafb351` | ChromaDB: raise HNSW ef so freshly built indexes return exact, machine-independent results |
| 2026-10-30 | `59285ad` | `30f7f15` | `30f7f15` | Phase 7: LLM-as-judge evaluation on 15 held-out queries (Task 13) |
| 2026-10-30 | `725b02c` | `28134b4` | `28134b4` | Add held-out eval set v2 and record its baseline before improvements |
| 2026-10-30 | `8f87d9c` | `7d03e52` | `7d03e52` | Phase 4: order tool, 3-agent CrewAI crew, structured output (Tasks 6, 7, 9) |
| 2026-10-30 | `a86a500` | `6ae7f24` | `6ae7f24` | Phase 6: FastAPI deployment and JSON-Lines logging (Tasks 11, 12) |
| 2026-10-30 | `b68381a` | `1eea3ce` | `1eea3ce` | Small-to-big generation and narrower order-ID hint, validated on held-out set |
| 2026-10-30 | `d135cb7` | `ae92b5e` | `ae92b5e` | Phase 8: Autogen review, governance, response cache (Tasks 14-16) |
| 2026-10-30 | `e0a3873` | `d5df585` | `d5df585` | Phase 0: project setup |
| 2026-10-30 | `e5edb86` | `8117964` | `bec0f86` | README: document fresh-clone reproducibility check |
| 2026-10-30 | `f784e68` | `8cac391` | `8cac391` | Phase 2: order dataset and knowledge base (Tasks 1-2) |
| 2026-10-31 | `ecd1aa9` | `59939c4` | `e7f3560` | Add optional real-LLM mode (MOCK_LLM=false) for all four LLM call sites |
| 2026-11-01 | `1e8994e` | `929f8d2` | `5d1dbe1` | Record the final-design real-LLM eval (gpt-oss-120b: 0.90/0.87/0.87/1.00) |
| 2026-11-01 | `9365736` | `63e6935` | `722c2ce` | Remove task and phase numbering from the README |
| 2026-11-01 | `e45f9e9` | `8b813df` | `5cca290` | Rename task-numbered demos, transcripts and results to descriptive names |
| 2026-11-02 | `42587e4` | `322d51c` | `4e23c21` | README fixes |
| 2026-12-11 | `15801f8` | `9c253e4` | `927e80f` | Phase 0: container footprint measurement tooling |
| 2026-12-11 | `21dc48c` | `c558352` | `4e604df` | Readiness: check the real state, log and retry a failed warm-up |
| 2026-12-11 | `2b75911` | `28cdd9c` | `22ce024` | Measurement: record the last /ready status so a missing ready time is explained |
| 2026-12-11 | `3bacdc4` | `38147cb` | `df1a1c3` | Phase 1: production container, settings, readiness and version endpoints |
| 2026-12-11 | `55be1c4` | `ed228e0` | `461be6d` | Transcript check: treat Windows/Linux path separators and timing padding as equal |
| 2026-12-11 | `6191944` | `90f2211` | `74d020c` | Production image: keep precompiled bytecode |
| 2026-12-11 | `6aa4f74` | `1777c1a` | `65d71e3` | Phase 1: measurements of the production image |
| 2026-12-11 | `8b30309` | `7d37fe1` | `8015374` | Measure the production image in real-LLM mode (2 real requests) |
| 2026-12-11 | `ad0a3e6` | `7086a0b` | `d350d4d` | Phase 0: free-tier limits, footprint measurements and host proposal |
| 2026-12-12 | `046399c` | `2a73c92` | `c7d0630` | Phase 2: harden the public service |
| 2026-12-12 | `098e7e4` | `8fd2d04` | `095577c` | Phase 2: measurements and decisions |
| 2026-12-12 | `33af52a` | `f963826` | `c7c4c69` | Phase 1: real-LLM mode measured in the container |
| 2026-12-12 | `9668f32` | `b836289` | `95e5499` | Phase 3: measurements of the pull-request gate |
| 2026-12-12 | `979b5d2` | `6d795c1` | `becb02c` | tests.yml: re-check transcripts once from a fresh index on failure |
| 2026-12-12 | `a10f5db` | `f99f3a9` | `2e81a5d` | Phase 3: main pipeline (build once, push to GHCR, deploy digest to staging) |
| 2026-12-12 | `a35245d` | `2e667a7` | `84288c8` | Phase 2: live per-request real mode measured |
| 2026-12-12 | `a7ceb0a` | `25b8a20` | `e3dbc62` | Phase 3: pull-request gate (lint, mock eval gate, image scans, secrets) |
| 2026-12-12 | `a90ea4d` | `53df44b` | `2a5b98f` | Merge pull request #2 from shahrohanshah777-oss/production-deployment |
| 2026-12-12 | `ba3c917` | `3a4e5f9` | `f1c61ce` | Merge pull request #1 from shahrohanshah777-oss/production-deployment |
| 2026-12-12 | `c2b218d` | `b18b427` | `f1190e5` | tests.yml: update the flake comment |
| 2026-12-12 | `c50a010` | `9063271` | `4f6cf7f` | docs: one-time Render setup for staging and production |
| 2026-12-12 | `e9f2a55` | `b54aa37` | `07c5ee8` | Measure per-request real mode in the production image (2 real requests) |
| 2026-12-12 | `eb1f0bb` | `b5e818c` | `789d6fb` | Install Debian security updates in the runtime image |
| 2026-12-12 | `ef09407` | `d48d7da` | `ca154a4` | Staging-only proxy-header diagnostic (GET /debug/client) |
| 2026-12-12 | `f72b987` | `c484612` | `d8cf657` | CI: demos from a fresh index; PR summary shows the head commit |
| 2026-12-12 | `fe0b55c` | `09c4472` | `254fa2e` | Phase 3: release pipeline (real-LLM eval gate, approval, production, auto-rollback) |
| 2026-12-14 | `14e5609` | `ed1272e` | `d2aede9` | Mask email addresses in production logs, as traces already do |
| 2026-12-14 | `3038dac` | `04afde2` | `ef15f09` | Merge pull request #6 from shahrohanshah777-oss/production-deployment |
| 2026-12-14 | `518c9ff` | `6b1a973` | `8103a93` | Merge pull request #4 from shahrohanshah777-oss/production-deployment |
| 2026-12-14 | `5eb22eb` | `ac67b2a` | `938d03b` | Phase 4: Langfuse tracing, hourly uptime check, release history page |
| 2026-12-14 | `6e8b44b` | `1a14aec` | `80a62cf` | Refer to the deployment plan in comments and docs |
| 2026-12-14 | `7b0931f` | `b13a815` | `5d7b5f3` | phase3.md: live rate-limit check after TRUSTED_PROXY_HOPS=3 |
| 2026-12-14 | `7c0fa39` | `1580e17` | `591200d` | Phase 4: dashboard spec, strict staging tracing check, fresh-instance smoke |
| 2026-12-14 | `7edbfab` | `eafd0f2` | `e0aff8d` | phase4.md: memory with tracing on (attack test) |
| 2026-12-14 | `a9455e9` | `36cb02f` | `ce1441f` | phase3.md: first release v0.1.0 (real-LLM eval gate, approval, production) |
| 2026-12-14 | `cbff182` | `816651d` | `feb7292` | Merge pull request #5 from shahrohanshah777-oss/production-deployment |
| 2026-12-14 | `cebbc04` | `8001e74` | `63e246f` | Attack test with tracing on: every request traced to a local OTLP receiver |
| 2026-12-14 | `eb94cef` | `8cff597` | `36c97ab` | Merge pull request #3 from shahrohanshah777-oss/production-deployment |
| 2026-12-14 | `fd9899b` | `39063d9` | `dcc4305` | Per-client limits: TRUSTED_PROXY_HOPS=3, as measured on Render |
| 2026-12-14 | – | `225964d` | `23dec51` | docs: map commit IDs from before the 2026-12-14 history rewrite |
| 2026-12-15 | – | `610b56b` | `d332b53` | Merge pull request #7 from shahrohanshah777-oss/production-deployment |
| 2026-12-15 | – | `cdcc494` | `2e15ec6` | Merge pull request #8 from shahrohanshah777-oss/production-deployment |
| 2026-12-15 | – | `d3e8cf7` | `470eeac` | Run the real-LLM release eval in daily batches within Groq's 100 requests a day |
| 2026-12-16 | – | `3f666cf` | `3fb975b` | Describe the project as independent work |
| 2026-12-16 | – | `48297aa` | `fa6b595` | Merge pull request #9 from shahrohanshah777-oss/production-deployment |
| 2026-12-16 | – | `94de9d2` | `939767a` | Retry a malformed judge reply and resume after a failed query in the release eval |
