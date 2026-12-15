# Free-tier limits (verified 2026-12-11)

Every row was read from the provider's own page on **2026-12-11**. Free tiers change often: re-check before relying on a number, and update this file with the new date. **Not confirmed** means the official pages read that day did not state it.

Constraint for this project: free, **no credit card**, no trial that converts to paid.

## Hosting candidates

| Host | Free, no card? | RAM / CPU | Sleep | Monthly limits | Deploy prebuilt image (GHCR, by digest) | Deploy API / hook | Verdict |
|---|---|---|---|---|---|---|---|
| **Render** (free web service) | Free plan exists. **No card: confirmed 2026-12-11.** Rohan created the account and was not asked for one. The docs don't state it either way | **512 MB, 0.1 CPU** | After **15 min** without inbound traffic; wake on next request "takes about one minute" | **750 instance hours** per workspace (sleeping time not counted). Bandwidth and build minutes count against Hobby's included **5 GB** outbound / **500** build min; with no payment method, going over suspends free services (bandwidth) or pauses builds (build minutes) until the month ends | **Yes**: image-backed services, public images from any reachable registry, reference `host/path/image@sha256:…`; must be linux/amd64 | **Deploy hook** with `imgURL=` carrying a tag or **digest** (one-off override). REST API: `POST /v1/services/{id}/deploys` (`imageUrl`), `POST /v1/services/{id}/rollback` (`deployId`), deploy status polling. API availability on free: not confirmed | **Recommended** (see below) |
| Railway (Free plan) | Yes, "No credit card required" | **0.5 GB**, up to 1 vCPU | After 5–10 min **without outbound traffic** | $5 credit/month (~500 MB RAM 24/7); services stop when spent | Not confirmed (docs read describe code deploys) | Not confirmed | Backup option; 3 services, 1 project |
| Zeabur (Free) | Yes, "No credit card required" | Not confirmed | Sleeps after inactivity | Not confirmed | Docker Hub-style image names; GHCR/digest not confirmed | **No** (0 API keys, 0 webhooks on Free) | No: no way to deploy from CI |
| Back4App Containers (Free) | Yes | **256 MB**, 0.25 CPU | Not confirmed | 100 GB transfer | Custom Docker | Not confirmed | No: 256 MB is too small |
| SnapDeploy (Free) | Yes, "no credit card and no trial clock" | 512 MB, 0.25 vCPU | After ~15 min; **only a browser visit wakes it**: scripts, CI and uptime checks get a 503 and do *not* wake it | **100 container-hours/month** (~4 days awake); 5 deploys per 12 h; **WebSockets are Always-On only** | Public images from Docker Hub, GHCR, Quay; digest not confirmed | Not confirmed | No: CI smoke tests can't wake it, no WebSockets |
| Koyeb | One free 512 MB / 0.1 vCPU service, but "We require a credit card" | — | — | — | — | — | Out (card) |
| Fly.io | $1 credit for 7 days without a card; ongoing $5/month needs a card | — | — | — | — | — | Out (card) |
| Hugging Face Spaces | Docker and Gradio Spaces "require a paid plan" (PRO $9/month) | — | — | — | — | — | Out (paid) |

Sources: render.com/docs/free, render.com/pricing, render.com/docs/faq, render.com/docs/deploying-an-image, render.com/docs/deploy-hooks, api-docs.render.com/reference/{create-deploy, rollback-deploy, update-service, list-deploys}, render.com/docs/health-checks, render.com/docs/logging, render.com/docs/environment-variables · railway.com/pricing, docs.railway.com/reference/pricing/free-trial · zeabur.com/pricing, zeabur.com/docs/en-US/pricing/free-plan · back4app.com/pricing/container-as-a-service · snapdeploy.dev/docs/free-tier · koyeb.com/docs/faqs/pricing · docs.fly.io/about/free-plan · huggingface.co/docs/hub/spaces-overview, huggingface.co/pricing.

### Render details that shape the design

- "Do not use them for production applications": Render positions free instances for hobby projects and previews. We use it for a public demo and state this honestly in the README.
- "Render might restart a Free web service at any time." Local filesystem changes are lost on spin-down, so in-memory sessions and `/add-document` additions don't survive a restart.
- No scaling beyond one instance, no persistent disk, no SSH/shell.
- Dashboard rollbacks go back only "to the two most recent previous deploys". Our rollback workflow redeploys a **recorded digest** through the deploy hook, so it doesn't depend on that limit.
- Health checks: an HTTP path can be set. A new deploy goes live only when it passes, and it's cancelled after 15 minutes. A running service that fails for 60 s is restarted. Free-specific availability isn't stated; health checks are listed for the Hobby workspace.
- Logs: Hobby workspace retention is **7 days** (not stated separately for free services). Capped at 6,000 log lines per 60 s per instance.
- Environment variables: `RENDER_EXTERNAL_URL`, `RENDER_GIT_COMMIT`, `RENDER_SERVICE_NAME`. **No image-digest variable**, so the digest goes in through our own environment variable or build argument.
- `PATCH /v1/services/{id}` lists a 402 "You must enter payment information" response. We avoid that endpoint and use the deploy hook (`imgURL`) to choose the digest.
- Requests to `/robots.txt` don't wake a sleeping service.

## Observability: Langfuse Cloud (Hobby)

| Item | Verified value |
|---|---|
| Price / card | Free, "No credit card required" |
| Allowance | **50k units / month**; units = traces + observations (spans, generations) + scores |
| Data access | 30 days |
| Users / projects | 2 users, unlimited projects |
| Ingestion | 1,000 req/min |
| Dashboards | Custom dashboards: yes on Hobby; Metrics API v2: 100 req/day |
| Over the allowance | No overage billing on Hobby ("—"); whether data is dropped or blocked is **not confirmed** |
| Python SDK | v5, built on OpenTelemetry (`@observe`, `start_as_current_observation(as_type="span"/"generation")`, `usage_details`, `cost_details`) |
| Sampling | `LANGFUSE_SAMPLE_RATE` / `sample_rate` (0–1, trace-level) |
| Disable | `LANGFUSE_TRACING_ENABLED=false` |
| Masking | `mask_otel_spans` (preferred) or legacy `mask` hook |
| Failure mode | "SDK errors are caught and logged" (setup page) |
| Keys / host | SDK: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` (EU `https://cloud.langfuse.com`, US `https://us.cloud.langfuse.com`). This app uses the OTLP endpoint instead (Phase 4): `LANGFUSE_SECRET_KEY` as a Bearer token plus `LANGFUSE_PROJECT_ID` |
| Cost | Ingested `cost_details` take priority over cost inferred from model price definitions |

Sources: langfuse.com/pricing, langfuse.com/docs/administration/billable-units, langfuse.com/docs/observability/sdk/python/{overview, instrumentation, setup, advanced-usage}, langfuse.com/docs/observability/features/{sampling, masking, token-and-cost-tracking}, langfuse.com/faq/all/enable-disable-tracing.

## LLM: Groq

| Item | Verified value |
|---|---|
| Rate limits shown for `openai/gpt-oss-120b` and `openai/gpt-oss-20b` | 30 RPM, 1K RPD, **8K TPM, 200K TPD** |
| Confirmed for this account | **2026-12-11, console.groq.com/settings/limits** (Rohan's free account, read after login): `openai/gpt-oss-120b` and `openai/gpt-oss-20b` each **30 RPM, 1K RPD, 8K TPM, 200K TPD**. The public docs page couldn't settle this because the extracted table wasn't labelled Free or Developer |
| **Current limit (2026-12-15)** | The release quota check's probe received `x-ratelimit-limit-requests: 100` for `openai/gpt-oss-120b` (release run 49480667770). Groq's public rate-limits table, read the same day, lists `openai/gpt-oss-120b` and `openai/gpt-oss-20b` at **10 RPM, 100 RPD, 8K TPM, 200K TPD**. The 2026-12-11 values above no longer apply; the release eval is designed for 100 requests a day |
| Headers | `x-ratelimit-remaining-tokens` (TPM), `x-ratelimit-remaining-requests` (RPD), `x-ratelimit-reset-*`; `retry-after` only on a 429 |
| Paid price (for **estimated** cost only) | gpt-oss-120b **$0.33** / 1M input, **$0.71** / 1M output; gpt-oss-20b $0.17 / $0.36 (console.groq.com/docs/models, 2026-12-11) |
| Card | Upgrading from Free to Developer needs a payment method, which implies Free doesn't (inference) |

## GitHub (public repository, personal account, Free plan)

| Feature | Verified value |
|---|---|
| Actions | Standard hosted runners "free and unlimited on public repositories". `ubuntu-latest` for public repos: **4 vCPU, 16 GB RAM, 14 GB SSD**. Job limit 6 h, 20 concurrent jobs |
| Container registry (GHCR) | "usage is free for public packages"; Container registry storage and bandwidth "currently free" (≥ 1 month notice before any change) |
| Environments | Available for public repos on Free. Required reviewers (up to 6). "Prevent self-review" is optional, so with it off the person who triggered the run can approve. Branch/tag deployment rules and environment secrets are available. Approval waits up to 30 days |
| Scheduled workflows | Minimum every 5 min; may be delayed or dropped under load; disabled after 60 days without repo activity (public repos). Wording from a summary of the page, not verbatim |
| Pages | Site ≤ 1 GB, soft limit 100 GB/month bandwidth, 10 builds/h (not applied to custom Actions workflows). Not for running an online business, so it's fine for a release-history page |
| Secret scanning | "Public repositories: Secret scanning runs automatically for free". Repository-level push protection: not confirmed as free |
| CodeQL | A license is needed only "on private repositories" |
| Dependabot alerts | Free for public repos: not confirmed on the page read |

Sources: docs.github.com billing pages for Actions and Packages, actions/reference/limits, actions/reference/runners/github-hosted-runners, the manage-environments and deployments-and-environments pages, the events-that-trigger-workflows page, pages/github-pages-limits, the code-scanning and secret-scanning introductions.
