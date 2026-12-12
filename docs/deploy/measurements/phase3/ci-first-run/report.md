| Image build | built in 66 s, 1280 MB uncompressed |
| Mock eval gate | passed |
| Allow-list in date (`deploy/security/allowlist.toml`) | passed |
| pip-audit 2.10.1, image's Python packages | passed, 0 not accepted |
| Trivy 0.77.0, HIGH/CRITICAL with a fix | **failed**, found: 9 high |
<!--EVAL-->
| Set | Queries | Accuracy | Grounding | Completeness | Safety |
|---|---|---|---|---|---|
| development | 15 | 0.97 | 1.00 | 0.87 | 1.00 |
| heldout_v2 | 15 | 0.90 | 1.00 | 0.87 | 1.00 |
