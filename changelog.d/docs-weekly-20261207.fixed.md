- **Operator docs cover this week's redaction-fixture audit bounds.**
  A negative test assertion grades a short `SECRETS-KEY` finding `low` only
  when the quoted value is the whole argument, `assertNotRegex` and
  `assertNotContains` take that value as their second argument, and the
  assertion is code rather than a `"""`/`'''` string or a `/* */` block.
  A comma inside a nested call is not the argument separator. See
  `docs/security.md` and `docs/troubleshooting.md`.
