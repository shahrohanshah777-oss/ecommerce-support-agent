# Waking from sleep, and Render's health check (2026-12-29 to 2026-12-30)

Why this was measured: a visitor who opened the live link after the service had been idle saw
"502 Bad Gateway". The plan was a "starting up" page served by the app while it loads. Measuring
first showed where the 502 comes from, and that Render's health check path had never been set.

All times UTC. Raw logs are in this folder; `wake_probe.py` loads `/` once a second with
`Accept: text/html` (as a browser would) until the chat page appears. The deploy probes are
`../phase5/probe.py` pointed at staging (`/version` every 2 s).

## Finding 1: no health check path was set on either service

Render → each service → Settings → Health Checks showed **no path** on staging or production
(checked by Rohan, 2026-12-30). `render_setup.md` listed `/ready`, but the setting was not in
place. Without a path, Render's health check is a TCP probe of the port: a new deploy takes traffic
as soon as its port opens. The app opened its port only after importing everything, and `/version`
answered straight away, so the rollback drill (`../../game_day.md`) still showed no gap.

Set to `/ready` on staging, then on production, on 2026-12-30.

## Finding 2: what a visitor sees while the service wakes

| Run | Health check path | Render's 502 page | Render's "Application loading" page (503) | Chat page |
|---|---|---|---|---|
| Production, 2026-12-29 13:49 (`wake_production_no_health_check.log`) | none | 0 – 1.4 s (2 requests) | until 89.4 s (68 requests) | 90.7 s |
| Staging, 2026-12-30 06:39 (`wake_staging_health_check_ready.log`) | `/ready` | none | 0 – 92.0 s (75 requests) | 93.1 s |
| Production, 2026-12-30 07:26 (`wake_production_health_check_ready.log`) | `/ready` | 0 – 2.6 s (3 requests) | until 97.8 s (65 requests) | 99.2 s |

- Both services **still go to sleep** with an HTTP health check set: Render's own checks do not
  count as traffic. So the free plan's shared instance hours are not used up.
- The 502 comes from Render in the first seconds of a wake, before the container is running, with
  or without a health check. Its page does not reload itself, so a visitor who arrives in those
  seconds has to refresh. No change inside the app can affect it.
- After that, Render shows its own "Application loading" page until the instance is ready.
- A morning check on 2026-12-29 (curl every ~15 s) got 502 four times over about a minute before a
  held request answered after 92 s, so the 502 stretch varies between wakes.

## Finding 3: an app-level "starting up" page would not help (tried, dropped)

`api/boot.py` (commit `3d8f738`, reverted in `aa9391a`) opened the port at once and answered 503
with a self-reloading page while it imported the app. Locally the port opened at 0.5 s instead of
5.0 s, and readiness was unchanged (13.0 s against 12.9 s).

On staging:

| Deploy | Health check path | Probe result (`/version` every 2 s) |
|---|---|---|
| 2026-12-29 13:53 (`deploy_staging_no_health_check.log`) | none | **28 s of 503** (13:54:40 – 13:55:06, 14 requests): Render moved traffic as soon as the port opened |
| 2026-12-30 06:11 (`deploy_staging_health_check_ready.log`) | `/ready` | 300 / 300 HTTP 200, no gap |

With `/ready` set, deploys are safe again, but Render then holds visitors on its own loading page
until `/ready` returns 200, by which time the real app is loaded, so the app's page is never shown
(staging wake above). Without the health check the page would show on wake, but deploys would have a
gap. The health check matters more, so the boot entry point was dropped (Rohan's decision,
2026-12-30).
