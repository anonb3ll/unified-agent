- **Operator docs cover this week's approval, dispatch, prompt, and ledger pitfalls.**
  Listing `event_log_query` still parks MCP and HTTP event reads until a human
  approves; the operator recovery exemption is only from the agent-access
  kill-switch, on human auth channels, and never from `/mcp`. Native headless
  launches bind Cursor/Claude/Codex prompts after `--`, Hermes with
  `--oneshot=`, Copilot with `--prompt=`, and Devin with `--print=`; a
  one-word Cursor prompt is refused. Dispatch-stack launch returns 503 when
  `task_list` or `dependency_list` is incomplete rather than launching from a
  partial graph. `system_doctor` row `gateway_decision_ledger` reports a
  recent decision-write failure; do not auto-retry a `LedgerWriteError`.
  Unknown `settings.toml` keys print "did you mean …?" on init, `settings
  check`, and startup.
