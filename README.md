# uptime-log

Results of the hourly production uptime check (`.github/workflows/uptime.yml`, `deploy/uptime_check.py`), one JSON line per check in `uptime/<YYYY-MM>.jsonl`:

| Field | Meaning |
|---|---|
| `at` | when the check ran (UTC) |
| `ok` | production answered `/health` and `/ready`, and the canary question correctly |
| `health_s` | seconds until `/health` answered. When `likely_cold` is true (≥ 10 s), the service was asleep and this is the cold start |
| `ready_s` | seconds until `/ready` answered |
| `canary_ms` | latency of the canary question (mock mode) |
| `git_sha` | the release that was live |
| `problem` | what failed, when `ok` is false |

This branch is written only by the workflow. The release history page (GitHub Pages) reads it.
