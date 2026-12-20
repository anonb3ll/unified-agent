- **Operator docs cover this week's planner-stats and review-scan bounds.**
  The HTTP hub runs `PRAGMA optimize` at start and every six hours
  (`UA_PLANNER_STATS_REFRESH_S`; `0` disables). The review-pipeline cron
  bounds `unified-agent-review scan` with `UA_REVIEW_SCAN_TIMEOUT_S`
  (default 14400 s) and parses stdout only. See `docs/database-operations.md`,
  `docs/automation.md`, and `docs/troubleshooting.md`.
