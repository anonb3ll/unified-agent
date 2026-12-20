- **The review pipeline bounds its scan and parses only stdout.**
  `deploy/review-pipeline-cron.sh` runs `unified-agent-review scan` under
  `timeout` (`UA_REVIEW_SCAN_TIMEOUT_S`, default 14400 s) when the binary
  exists and logs `FAIL scan-timeout` on expiry. Stderr is read separately,
  so a warning no longer turns a good scan into "unable to parse output".
