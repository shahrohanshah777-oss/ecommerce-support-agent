# eval-history

The release ledger of the e-commerce support agent: one JSON record per release attempt, in
`deploy/eval_gate/history/`, written only by `.github/workflows/release.yml` on `main`.

A record holds:
- the tag, commit and image digest;
- when the real-LLM eval started and finished, and whether it was attempted or skipped by a manual override (with the written reason);
- the verdict (pass, fail, incomplete or overridden) and the reasons for it;
- the scores and the reference they were compared against;
- tokens and duration;
- whether the release reached production, with a link to the GitHub Release.

This branch is separate from `main` because `main` accepts changes only through pull requests, and a release
records its own result. The release workflow reads it back for two things:
- the **one real eval a day** rule: attempts that failed count, because they spent Groq tokens;
- the **reference scores**: the last released run.

The public release history page is built from it.
