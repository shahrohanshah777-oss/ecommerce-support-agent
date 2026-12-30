# Runbook

How to operate the live service: ship, roll back, rotate secrets, and what to do when something it depends on fails.

**Where things are**

| What | Where |
|---|---|
| Production | `vars.SERVICE_URL` of the GitHub Environment `production` (Render service `ecommerce-support-agent`) |
| Staging | `vars.SERVICE_URL` of the Environment `staging` (Render service `ecommerce-support-agent-staging`) |
| What production runs | `GET /version`: `git_sha`, mode, tracing counters |
| Images | `ghcr.io/shahrohanshah777-oss/ecommerce-support-agent`, tagged with the commit SHA; deploys use the digest |
| Release history | GitHub Releases, and the history page on GitHub Pages (from the `eval-history` branch) |
| Traces and dashboard | Langfuse (EU), production project, dashboard "Nykaa support agent: production" |
| Uptime log | `uptime-log` branch; failures open an issue labelled `uptime` |

## Deploy

1. **Merge a PR to `main`.** `deploy.yml` builds the image once, pushes it, deploys its digest to staging and smoke-tests it. Nothing reaches production.
2. **Tag a release** on a `main` commit whose staging run passed: `git tag -a vX.Y.Z <sha> -m "..." && git push origin vX.Y.Z`. Pushing the tag starts `release.yml`:
   - **The real-LLM eval runs in daily batches.** Groq's free tier allows 100 requests a day; one question uses about 7, and 25 a day are kept for the live demo. Expect about 9–10 questions on day 1 and the rest on day 2.
   - **Only one batch per 24 hours.** A tag pushed less than 24 hours after the previous batch started is refused at the quota check, at the cost of one 16-token probe. Tag just after the 24 hours.
3. **Resume the next batch by hand.** The 6-hourly schedule is meant to do it, but GitHub often delays or drops scheduled runs. 24 hours after the last batch started: **Actions → release → Run workflow**, tag = the same tag, override reason empty.
4. **Approve.** When the eval passes, the run waits for the `production` Environment: **Review deployments → production → Approve and deploy**. Look at the scores in the run's summary first.
5. **Automatic checks after deploy.** Production smoke tests run. If they fail, the workflow rolls back to the release production was running and opens an issue.

**Changing a Render environment variable:** choose **Save only**, never "Save and deploy". Render's own deploy may use the image in the service's settings, which is the first image ever deployed, not the current digest; Render's docs don't say which. The change takes effect at the next CI deploy: a merge, a release, or a rollback to the current release.

## Roll back

**Automatic:** a release whose production smoke tests fail is rolled back by `release.yml`, which then opens an issue.

**Manual:** **Actions → rollback → Run workflow**.

| Input | Production | Staging |
|---|---|---|
| environment | `production` | `staging` |
| tag | a release tag; **empty = the release before the one running now** | a release tag |
| commit | not allowed: production takes released images only | or the full SHA of a commit built by `deploy.yml` |
| reason | required | required |

- **Production needs your approval**, the same as a release.
- **What it does:** deploys the target's digest, waits for a new instance reporting its SHA, then runs the smoke tests.
- **Records:** timings go in the run summary. For production, an issue labelled `rollback` is opened; close it when production is back on the newest release.
- **Roll forward** the same way, with the newer tag.
- **A target must accept today's settings.** Render's environment variables are shared by every image deployed to the service, and an older release may reject newer settings at startup.
  - **`v0.1.0` can't be a target:** it requires `LANGFUSE_PUBLIC_KEY` alongside `LANGFUSE_SECRET_KEY`, and production has used a secret key with a project ID since Phase 4 (game day, 2026-12-18).
  - **If a target fails to start,** Render keeps the running instance, so users see no downtime. The rollback reports **FAILED** and names what is still running.
  - **When changing a setting,** keep it readable by the releases you may need to return to: add new variables and stop using old ones, rather than renaming them in one step.
- **Measured times:** `game_day.md`.

**Restore staging** after an experiment: rollback with environment `staging` and commit = the newest `main` SHA. Or re-run the last `deploy` run on `main`.

## Rotate a secret

Never paste a secret into chat, an issue, a commit or a log. Each one lives in exactly the places below.

| Secret | Lives in | Rotate |
|---|---|---|
| Groq API key | GitHub Environment `real-llm` → `GROQ_API_KEY`; Render production → `GROQ_API_KEY` | Create a new key in the Groq console. Update both places (Render: **Save only**). Then roll back production to its current release to apply it, and delete the old key in Groq. |
| Langfuse key (app) | Render production and staging → `LANGFUSE_SECRET_KEY` (and `LANGFUSE_PROJECT_ID`, not secret) | Create a new key in that Langfuse project. Update Render (**Save only**) and redeploy, then delete the old key. Check that `/version` shows `exported_batches` rising and `failed_batches` at 0. |
| Langfuse key (dashboards) | GitHub Environment `langfuse` → `LANGFUSE_DASHBOARD_KEY` | Create a new key in the production project, update the secret, and run `dashboards` with **verify**. Then delete the old key. |
| Render deploy hooks | GitHub Environments `staging` and `production` → `RENDER_DEPLOY_HOOK` | Regenerate the hook where it was copied (the service's **Settings → Deploy Hook**) and update the secret. The next deploy or rollback proves it works. |
| Admin token (optional) | Render → `ADMIN_TOKEN`, at least 32 characters | Generate a new random value, set it with **Save only**, then redeploy. Without it, `/add-document` stays disabled. |

**If a secret leaked:** rotate first, then look for use. For Groq that's the console's usage page; for Langfuse, unexpected traces; for a deploy hook, Render's deploy history.

## When something fails

### Groq's quota runs out

- **Live service:** real-mode requests fall back to mock. The response says so (`mode_note`), and the dashboard's **Fallbacks from real to mock** rises. Mock mode is unaffected.
- **Release eval:** the quota check refuses to start, and a batch stops early and resumes the next day. The attempt expires after 7 days.
- **To ship anyway**, for example an urgent fix when Groq is unavailable for days: **Actions → release → Run workflow** with `quota_override_reason` of at least 20 characters. The release skips the real eval, the reason goes into the release notes and the ledger, and the history page marks it. Your approval is still required. Use it rarely.

### Production is down

1. The uptime check opens an issue labelled `uptime`, if it runs; it's only a sample (about 10 of 100 scheduled hourly checks ran in four days, `measurements/phase4.md`).
2. **Open `/health`.** The free service sleeps after 15 minutes idle; the first request can take about 100 s to wake it (measured 98 s). A slow first answer is not an outage. While it wakes, Render answers with its own pages: a 502 for the first few seconds, then "Application loading" (503). If deploys switch traffic before the app can answer, check that Settings → Health Checks → Health Check Path is `/ready` on that service.
3. **Check Render:** the service's **Events** and **Logs**, and Render's status page.
4. **If the newest deploy is the cause,** roll back (above).
5. **If Render itself is down,** there's no second host. Wait, and leave the issue open with what you saw. The uptime check closes it when production passes again.

### A free tier changes

Re-check the limits in `free_tier_limits.md` against the providers' pages and record the date.
- **If a service starts asking for a card:** stop; don't add one. Pick a replacement from `free_tier_limits.md` and record the decision in `decisions.md`.
- **Groq limits change:** the gate's budget is in `deploy/eval_gate/quota_check.py` and `real_gate.py` (`RESERVE_REQUESTS`, `FIRST_QUERY_ESTIMATE`). A tighter limit means more batches.
- **Langfuse units:** the monthly arithmetic is in `decisions.md`. Lower `TRACE_SAMPLE_MOCK` (Render, **Save only**, then redeploy) to trace less.
- **Scheduled workflows:** GitHub disables them after 60 days without activity in the repository. Re-enable them in **Actions**.

### Langfuse is unreachable

- **Production keeps answering.** Spans are exported in the background and a failed export is only counted (`/version` → `tracing.failed_batches`). The release smoke test reports tracing as a warning, never a failure.
- **Staging deploys fail while it lasts,** because staging's smoke test requires traces to arrive (`--tracing check`). That blocks new releases, since they need a passed staging run. Wait, then re-run the failed `deploy` job.
- **The dashboard** shows a gap for that period.

### A deploy fails in staging

The smoke test output in the `deploy` run names the failed check.
- **Fix it in a new PR.** Production is unaffected: a release needs a commit whose staging run passed.
- **Staging keeps the failed build** until the next good deploy, or until you restore it (above).

## Reading the dashboard

Langfuse → production project → **Dashboards → "Nykaa support agent: production"**. Set the time range at the top. The widgets are defined in `deploy/dashboards/production.json`; change them there and run `dashboards` → **apply**, never in the UI.

- **Sampling:** mock requests are traced at 25%, real ones always. Counts show patterns, not exact traffic.
- **Latency per stage:** `POST /ask` is the whole request. `crewai` is usually the largest, and in real mode the model calls (`llm: openai/gpt-oss-120b`) dominate. A cold start doesn't appear here: it happens before the request reaches the app.
- **Real-mode cost:** the tokens and estimated-cost tiles are totals; divide by **Real-mode requests** for one request. The cost is an estimate at Groq's paid rates; the actual cost is $0.
- **Refusals, injections, escalations, fallbacks, errors:** a sudden rise after a release points at that release (compare the `release` on the traces). Rising fallbacks mean the Groq quota or the daily real-mode budget ran out.
- **Answer-cache hits** count against all retrievals; repeated questions should hit the cache.
