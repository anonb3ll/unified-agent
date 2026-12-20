- **Operator docs cover this week's audit-alibi, WIP, export-identity, and release-roll pitfalls.**
  A redaction-fixture alibi requires the quoted secret to be the whole
  argument; `assertNotRegex`/`assertNotContains` count only their second
  argument, and an assertion inside a `/* */` or triple-quoted block is not
  code. Queue backpressure reports each agent's effective WIP cap
  (`UA_AGENT_WIP_OVERRIDES`), the fleet hard default is 2× the soft cap, and
  `UA_FLEET_WIP_MAX` no longer borrows the dispatch live-run ceiling. Public
  commit-identity splits the Gmail-on-mirror allowance from the source-repo
  refusal, and the export rewrites fleet labels in code as well as prose.
  A node-release roll locks the worktree as it creates it.
