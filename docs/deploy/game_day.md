# Game day (2026-12-18, completed 2026-12-26)

Two drills from the plan:
1. Ship a harmless broken build to staging and confirm the smoke tests block it.
2. Roll production back for real, then forward.

All times are UTC. Run links are in each section.

## 1. A broken build is blocked in staging

**The break:** branch `game-day/broken-proxy-hops`, commit `9919796`, changes one line of `deploy/Dockerfile`: `TRUSTED_PROXY_HOPS=3` becomes `1`.
- **It's a real bug, reintroduced on purpose.** It's the Phase 3 bug: behind Render's proxies, the per-client rate limits read a proxy's address, so every request looks like a new client and the limits never trigger.
- **The app still works.** It answers normally; only the limits stop working. Unit tests and the mock eval can't see this, which is why staging checks it.
- **The branch is never merged.** Its image stays in GHCR, unused.

| Step | Run | Time | Result |
|---|---|---|---|
| Build the image from the branch (`deploy.yml`, manual) | [50319853862](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/50319853862) | 14:51–14:53 | **passed**, including the mock eval gate inside the image: CI can't see this bug |
| Deploy it to staging (`rollback.yml`, staging, commit `9919796`) | [50320333499](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/50320333499) | 14:54–14:56 | **blocked**: smoke tests 12/13 |
| Restore staging to `main` (`rollback.yml`, staging, commit `bb6da25`) | [50320763403](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/50320763403) | 14:56–14:58 | passed, 13/13 |

**The check that failed:**

```
FAIL  rate limits key on the client's address: limits use X-Forwarded-For position [-1], client is at [-3] (TRUSTED_PROXY_HOPS=1)
```

The other 12 checks passed: health, readiness, version, headers, the three canary questions and traces. The new instance served the broken build 103 s after the deploy call.

**Why this blocks a release:** `release.yml` promotes only a commit on `main` whose staging run passed. This commit is on neither.

## 2. Production rollback: the first attempt failed safely

**What was tried:** `rollback.yml` with environment `production` and no tag, so it targets the release before the one running. Production was running `v0.2.4` (`298e079`), so the target was `v0.1.0` (`eb94cef`, digest `sha256:91030bc7…`). Rohan approved it. Run: [50321218031](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/50321218031), issue #15.

| Time | Event |
|---|---|
| 14:58:56 | Probe starts: `GET /version` every 2 s (`measurements/phase5/probe.py`). Production was asleep. |
| 15:00:16 | Production awake: the first answer took 12.7 s, after 80 s of timeouts (the probe's 20 s limit). |
| 15:06:13 | Approval given; the job starts. |
| ~15:06:20 | Render accepts the deploy of `v0.1.0`'s digest. |
| 15:06–15:26 | The smoke test waits for `/version` to report `eb94cef`. It never does: `v0.2.4` answers throughout. |
| 15:26:48 | Smoke test timeout (1,200 s). The run fails and opens issue #15. |

**Cause:** `v0.1.0` refuses to start with production's current settings.
- Its startup check requires `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` together.
- Since Phase 4, production sets a secret key and a project ID, with no public key.
- Reproduced with `v0.1.0`'s `api/settings.py` and those variables: `ConfigError: set both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY, or neither`.

**Effect on users: none.** Render never got a healthy `v0.1.0` instance and kept `v0.2.4` serving. The probe measured this (raw log: `measurements/phase5/probe_rollback_to_v0.1.0.log`):

| Measure | Result |
|---|---|
| answers after waking (15:00:16–15:28:18) | 831, all HTTP 200 from `298e079` |
| failed requests after waking | 0 |
| mean / max response time | 242 ms / 12.7 s (the max is the wake-up answer) |

**One thing seen but not explained:** `/version`'s `started_at` changed during the attempt, from 14:59:55 to 15:08:39. So a new `v0.2.4` process started about 2 minutes after the deploy call, with no failed request and no slow answer around that time. Render's docs don't say whether it restarts the old instance when a deploy fails.

**What changed because of it:**
- **The record was wrong, and is fixed.** The issue said "rolled back to v0.1.0" and gave a serving time that was really the timeout; issue #15 was corrected by hand. `rollback.yml` now reads what the service runs after the smoke tests and titles the record accordingly: rolled back; rolled back but failing; or FAILED, still running the old release.
- **Runbook rule added:** a rollback target must accept the service's current settings. When changing a setting, add the new variable and stop using the old one, rather than renaming in one step.
- **`v0.1.0` is not a usable rollback target.** The automatic rollback in `release.yml` targets the release production is *running*, which is `v0.2.4`, so it is unaffected.

## 3. Production rollback between compatible releases

Run on 2026-12-26, once `v0.2.6` was released (it passed the real eval gate on 15/15 queries, run [51920531499](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/51920531499)). Both releases accept today's settings and have the same app code; they differ only in the release pipeline.

A probe (`measurements/phase5/probe.py`) sent `GET /version` to production every 2 s for the whole drill. Raw log: `measurements/phase5/probe_rollback_v0.2.6_v0.2.4.log`.

### Step 1: roll back `v0.2.6` → `v0.2.4`

`rollback.yml` with no tag, so it chose the release before the running one. It saw `172e8e3` (`v0.2.6`) and picked `v0.2.4` (`sha256:1cf18391…0d6556b`), skipping `v0.2.5`, which was never released. Run [51922299344](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/51922299344), record issue [#19](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/issues/19).

| Time | Event |
|---|---|
| 08:32:36 | Rollback dispatched; waits for the production approval |
| 08:35:12 | Approved; job starts |
| 08:35:26 | Render accepts the `v0.2.4` image |
| 08:36:59 → 08:37:01 | Probe sees the switch: last answer from `172e8e3`, first from `298e079` |
| 08:37:08 | Smoke tests see the new instance (102 s after the deploy started) |
| 08:37:42 | Smoke tests PASS (12/12), including a trace sent to Langfuse |
| 08:37:44 | Job done (2 min 32 s from approval); issue #19 opened |

### Step 2: roll forward `v0.2.4` → `v0.2.6`

`rollback.yml` with `tag=v0.2.6` (`sha256:5603d7c4…fced73d`). Run [51922885657](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/51922885657), record issue [#20](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/issues/20).

| Time | Event |
|---|---|
| 08:38:09 | Roll-forward dispatched |
| 08:38:49 | Approved; job starts |
| 08:38:59 | Render accepts the `v0.2.6` image |
| 08:40:47 → 08:40:49 | Probe sees the switch: last answer from `298e079`, first from `172e8e3` |
| 08:41:02 | Smoke tests see the new instance (123 s after the deploy started) |
| 08:43:39 | Smoke tests PASS (12/12) |
| 08:43:42 | Job done (4 min 53 s from approval); issue #20 opened |

The tracing check was the slowest step here (08:41:08 → 08:43:39). At 25% sampling it keeps asking mock questions until one is traced; in step 1 the same check took about 30 s.

### Effect on users

**No downtime.** The probe sent 343 requests from 08:32:31 to 08:43:49 and **every one returned HTTP 200**: 135 from `v0.2.6`, then 114 from `v0.2.4`, then 91 from `v0.2.6` again. Render kept the old instance serving until the new one was healthy, then switched with no gap between two probes (2 s). Probe response times: p50 158 ms, p95 419 ms, max 1,612 ms.

| | Image accepted → traffic switched | Approval → job done |
|---|---|---|
| Rollback to `v0.2.4` | about 94 s | 2 min 32 s |
| Roll forward to `v0.2.6` | about 110 s | 4 min 53 s |

### What this shows

- A manual rollback to the previous release takes about 2.5 minutes after approval, and users see nothing.
- The rollback picks its target from what production is actually running, so it skipped the unreleased `v0.2.5` correctly.
- Section 2's lesson holds: a target must accept today's settings. Every release from `v0.2.4` on does.
