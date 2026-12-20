"""Redaction-fixture grading (#2809, PR #1643 review H1/H2/M1/M2).

A value a *test* asserts is masked grades low. Everything that could turn that
into a way to hide a real key stays high, and each test below pins one bound:
the file must be a test, the hit's own line and every other line that carries a
secret are never alibis, the assertion must be code (a single-line `#`/`//`
comment and a single-line string are not) taking the value as a quoted argument
in a negative position, every match on a hit line is judged, the assertion
search is bounded, and a vendor key shape never downgrades whatever the file
says.
"""

import time

import pytest

from unified_agent.audit import engine, rules, run_audit
from unified_agent.audit.baseline import path_key

# 16 characters: inside the fixture length cap, outside the generic assignment
# rule's minimum. Not a placeholder word, so only the rules under test decide.
VALUE = "Zq8vR2mN4kL7pX1w"
# An AWS access key id is exactly 20 characters, so a 24-character cap alone
# would have let it through (H2).
AWS_KEY_ID = "AKIA" + "Q7Z3XK9M2P4R6T8V"
# Built by concatenation so this file holds no contiguous vendor-shaped literal.
GITHUB_PAT = "github_pat_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"
VENDORED_JS = 'import{ai}from"ai";var x=eval(t);\n'


def make_project(tmp_path, files: dict[str, str]):
    root = tmp_path / "proj"
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return root


def secrets(report):
    return [fd for fd in report["findings"] if fd["rule"] == "SECRETS-KEY"]


def severities(report):
    return [fd["severity"] for fd in secrets(report)]


class TestRedactionFixtureAssertions:
    """#2809: a value the file itself asserts is masked is a fixture, not a leak.

    The vendored plugin's redaction test wrote the three passwords it proves are
    masked, and every plugin sync refiled them as HIGH (rows #2756, #2780,
    #2805). The value is short, the file is a test, and a nearby negative
    assertion names it, so it grades low.
    """

    @staticmethod
    def _fixture_file(password: str, *, blank_lines: int = 0) -> str:
        url = "postgres://" + ":".join(("admin", password)) + "@db.example.com/mydb"
        body = [f'  const result = redactCommand("psql {url}");']
        body.extend([""] * blank_lines)
        body.append(f'  expect(result).not.toContain("{password}");')
        return "\n".join(body) + "\n"

    def test_a_short_value_asserted_absent_grades_low(self, tmp_path):
        root = make_project(tmp_path, {"tests/redaction.test.ts": self._fixture_file("s3cret")})
        report = run_audit(root)
        found = secrets(report)
        assert [fd["severity"] for fd in found] == ["low"]
        assert "redaction fixture" in found[0]["message"]
        assert report["status"] != "fail"

    def test_a_long_value_stays_high_even_when_asserted_absent(self, tmp_path):
        key = "Zq8vR2mN4kL7pX1w" + "b6Hj3Ks9Qe2"
        root = make_project(tmp_path, {"tests/redaction.test.ts": self._fixture_file(key)})
        assert severities(run_audit(root)) == ["high"]

    def test_an_assertion_beyond_the_window_keeps_high(self, tmp_path):
        text = self._fixture_file("s3cret", blank_lines=12)
        root = make_project(tmp_path, {"tests/redaction.test.ts": text})
        assert severities(run_audit(root)) == ["high"]

    @pytest.mark.parametrize(
        "assertion",
        [
            'assert "{v}" not in output',
            'assertNotIn("{v}", output)',
            'expect(output).not.toMatch("{v}")',
        ],
    )
    def test_each_negative_assertion_spelling_qualifies(self, tmp_path, assertion):
        password = "s3cret"
        url = "redis://" + ":".join(("default", password)) + "@cache.example.com"
        text = f'out = redact("{url}")\n{assertion.replace("{v}", password)}\n'
        root = make_project(tmp_path, {"tests/test_redaction.py": text})
        assert severities(run_audit(root)) == ["low"]

    def test_an_unasserted_short_value_stays_high(self, tmp_path):
        url = "postgres://" + ":".join(("admin", "s3cret")) + "@db.example.com/mydb"
        root = make_project(tmp_path, {"app.py": f'DSN = "{url}"\n'})
        assert severities(run_audit(root)) == ["high"]


class TestFixtureDowngradeBounds:
    """The bounds that keep the downgrade from hiding a real key (H1/H2/M2)."""

    def test_a_negative_assertion_outside_a_test_file_stays_high(self, tmp_path):
        """H1: a comment in application code is not a test."""
        text = f'API_KEY = "{VALUE}"\nassert "{VALUE}" not in dump\n'
        root = make_project(tmp_path, {"src/app/config.py": text})
        assert severities(run_audit(root)) == ["high"]

    def test_a_vendor_key_id_stays_high_in_a_test(self, tmp_path):
        """H2: an AWS key id is 20 characters; the length cap cannot carry this."""
        text = f'API_KEY = "{AWS_KEY_ID}"\nassert "{AWS_KEY_ID}" not in dump\n'
        root = make_project(tmp_path, {"tests/test_config.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_the_hit_line_is_not_its_own_alibi(self, tmp_path):
        """H1: a one-line hit that also carries a real negative assertion keeps high.

        The comment form (`API_KEY = "…"  # assert not in logs`) never qualifies
        because it takes no argument; this case isolates the own-line rule, which
        only bites when the hit line itself holds a proper `not.toContain("…")`.
        """
        text = f'API_KEY = "{VALUE}"; expect(redact(API_KEY)).not.toContain("{VALUE}");\n'
        root = make_project(tmp_path, {"tests/test_config.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_positive_rust_assertion_stays_high(self, tmp_path):
        text = f'let api_key = "{VALUE}";\nassert!(out.contains("{VALUE}"));\n'
        root = make_project(tmp_path, {"tests/redaction_test.rs": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_rust_assertion_that_is_positive_before_a_negative_clause_stays_high(self, tmp_path):
        """`!a.is_empty() && b.contains(v)` is a positive assertion."""
        text = f'let api_key = "{VALUE}";\nassert!(!out.is_empty() && out.contains("{VALUE}"));\n'
        root = make_project(tmp_path, {"tests/redaction_test.rs": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_positive_python_assertion_stays_high(self, tmp_path):
        text = f'API_KEY = "{VALUE}"\nassert "{VALUE}" in out, "not in"\n'
        root = make_project(tmp_path, {"tests/test_redaction.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_string_that_merely_mentions_an_assertion_stays_high(self, tmp_path):
        """H1: the review's `.mcp.json` probe — a sibling string, not an assertion."""
        text = (
            '{"TOKEN": "' + AWS_KEY_ID + '",\n "note": "assert ' + AWS_KEY_ID + ' not in output"}\n'
        )
        root = make_project(tmp_path, {"tests/fixtures.json": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_comment_on_another_line_is_not_an_assertion(self, tmp_path):
        text = f'API_KEY = "{VALUE}"\n# assertNotIn("{VALUE}", logs)\n'
        root = make_project(tmp_path, {"tests/test_redaction.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_string_holding_the_call_on_another_line_is_not_an_assertion(self, tmp_path):
        note = 'NOTE = "see assertNotIn(' + "'" + VALUE + "'" + ', x)"'
        text = f'API_KEY = "{VALUE}"\n' + note + "\n"
        root = make_project(tmp_path, {"tests/test_redaction.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    @pytest.mark.parametrize("prefix", ["ASIA", "sk-", "rk_live_", "xapp-"])
    def test_a_vendor_key_shape_never_downgrades(self, tmp_path, prefix):
        """#1643 round 3: every detected vendor prefix must be excluded from the cap."""
        value = prefix + "Q7Z3XK9M2P4R6T8V"
        url = "postgres://" + ":".join(("admin", value)) + "@db.example.com/mydb"
        text = f'DSN = "{url}"\nassert "{value}" not in out\n'
        root = make_project(tmp_path, {"tests/test_redaction.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_short_decoy_does_not_hide_a_vendor_value_on_the_same_line(self, tmp_path):
        """H1 round 3: only the first match per line used to be judged."""
        text = f'token = "{VALUE}"; pat = "{GITHUB_PAT}"\nassertNotIn("{VALUE}", out)\n'
        root = make_project(tmp_path, {"tests/test_probe.py": text})
        report = run_audit(root)
        found = secrets(report)
        assert [fd["severity"] for fd in found] == ["high"]
        assert "GitHub fine-grained" in found[0]["message"]

    def test_a_short_decoy_does_not_hide_a_second_generic_value_on_the_same_line(self, tmp_path):
        second = "Hq7vR2mN4kL7pX1w"
        text = f'token = "{VALUE}"; password = "' + second + f'"\nassertNotIn("{VALUE}", out)\n'
        root = make_project(tmp_path, {"tests/test_probe.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_two_hit_lines_cannot_clear_each_other(self, tmp_path):
        """Each hit line holding the other's assertion is still two hits."""
        other = "Hq7vR2mN4kL7pX1w"
        text = (
            f'token = "{VALUE}"; assertNotIn("{other}", out)\n'
            'password = "' + other + '"; assertNotIn("{VALUE}", out)\n'
        )
        root = make_project(tmp_path, {"tests/test_redaction.py": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_the_python_assertion_template_stays_linear_on_whitespace(self):
        """Round 4: `\\s*\\(?\\s*` split a 20k-space run every way it could.

        Measured 3.15 s at 20k spaces and 13.56 s at 40k before the rewrite; the
        bounded `[ \\t]{0,8}` form is milliseconds. A hit line puts the long line
        inside the assertion window, which is where the template runs.
        """
        # 100k, not 20k: the old template costs 3.15 s at 20k spaces and 5.17 s
        # at 20k tabs, so a CI runner a few times faster would pass a reverted
        # template under a 5 s limit. At 100k the old form needs ~85 s.
        for pad in (" " * 100_000, "\t" * 100_000):
            text = f'token = "{VALUE}"\nassert{pad}x\n'
            started = time.monotonic()
            list(rules.check_secrets("tests/test_redaction.py", text))
            assert time.monotonic() - started < 5

    def test_the_assertion_search_stays_linear_on_a_long_assert_line(self):
        """M2: the unbounded `assert [^\\n;]* token` template took 23 s at 16k."""
        # The hit puts the long line inside the assertion window, which is where
        # the old template backtracked (42 s measured at this size).
        text = f'token = "{VALUE}"\n' + "assert " * 16_000 + "\n"
        started = time.monotonic()
        list(rules.check_secrets("tests/test_redaction.py", text))
        assert time.monotonic() - started < 5


class TestBaselineSyncSuffix:
    def test_a_trailing_sync_suffix_is_stripped_from_a_synced_version_dir(self):
        assert path_key("plugins/synced/x/plug~g12/c.py") == path_key("plugins/synced/x/plug/c.py")
        assert path_key("a/plug~g12/c.py") != path_key("a/plug/c.py")  # #2831

    def test_a_mid_segment_suffix_is_not_stripped(self):
        """M2: `~g\\d+` must stay anchored to the end of the segment.

        Unanchored, `cache~g12backup` would collapse onto `cachebackup`, so two
        different files would share one baseline identity.
        """
        synced = "plugins/synced/x"
        assert path_key(f"{synced}/cache~g12backup/c.py") != path_key(f"{synced}/cachebackup/c.py")


class TestPluginTrashScope:
    """M1: the `.trash` skip is bound to the agent home, not to any repo."""

    @pytest.fixture
    def agent_home(self, tmp_path, monkeypatch):
        home = tmp_path / "agent-home"
        home.mkdir()
        monkeypatch.setenv("UA_NODE_CLAUDE_HOME", str(home))
        return home

    def test_the_agent_homes_trash_is_skipped_and_the_live_tree_is_not(self, agent_home, tmp_path):
        trash = agent_home / "plugins" / ".trash" / "stamp-1" / "creds.py"
        trash.parent.mkdir(parents=True)
        trash.write_text(f'API_KEY = "{VALUE}"\n')
        live = agent_home / "plugins" / "live" / "creds.py"
        live.parent.mkdir(parents=True)
        live.write_text(f'API_KEY = "{VALUE}"\n')

        paths = {fd["path"] for fd in secrets(run_audit(agent_home))}
        assert not any(".trash" in p for p in paths)
        assert any("live" in p for p in paths)

    def test_a_repository_plugins_trash_is_still_scanned(self, agent_home, tmp_path):
        root = make_project(tmp_path, {"plugins/.trash/stamp-1/creds.py": f'API_KEY = "{VALUE}"\n'})
        paths = {fd["path"] for fd in secrets(run_audit(root))}
        assert any(".trash" in p for p in paths)

    def test_a_plugin_store_that_is_itself_a_repository_stays_scanned(self, agent_home):
        """M1-A: a repo rooted at <home>/plugins makes its trash tracked source."""
        trash = agent_home / "plugins" / ".trash" / "stamp-1"
        trash.mkdir(parents=True)
        (trash / "creds.py").write_text(f'API_KEY = "{VALUE}"\n')
        # A `.git` file (worktree or submodule) is a work tree, as git treats it.
        (agent_home / "plugins" / ".git").write_text("gitdir: /nonexistent\n")

        paths = {fd["path"] for fd in secrets(run_audit(agent_home))}
        assert any(".trash" in p for p in paths)

    def test_staged_blobs_never_skip_a_repository_trash(self, agent_home):
        """M1-B: staged inspection reads tracked source, so the walk never skips."""
        repo = agent_home / "repo"
        repo.mkdir()
        assert not engine._walk_skips(repo, "plugins/.trash/stamp-1/creds.py")
        assert not engine._walk_skips(agent_home, "plugins/.trash/stamp-1/creds.py")

    def test_a_staged_path_that_resolves_into_the_home_trash_is_scanned(self, agent_home, tmp_path):
        """M1-B: a symlinked `.trash` cannot make staged source look skipped."""
        (agent_home / "plugins" / ".trash").mkdir(parents=True)
        repo = tmp_path / "repo"
        (repo / "x").mkdir(parents=True)
        (repo / "x" / ".trash").symlink_to(
            agent_home / "plugins" / ".trash", target_is_directory=True
        )
        assert not engine._walk_skips(repo, "x/.trash/creds.py")

    def test_the_agent_home_trash_is_skipped_but_a_project_trash_is_not(self, agent_home, tmp_path):
        root = make_project(
            tmp_path,
            {
                "plugins/.trash/1795565619192-19833-abc/833bb33c/src/app.js": VENDORED_JS,
                "plugins/synced/cf6a9d98_618386b0/833bb33c~g2/src/app.js": VENDORED_JS,
            },
        )
        # A project root is not the agent home: both copies are source here.
        paths = [f["path"] for f in run_audit(root)["findings"] if f["rule"] == "LLM-EVAL"]
        assert paths == [
            "plugins/.trash/1795565619192-19833-abc/833bb33c/src/app.js",
            "plugins/synced/cf6a9d98_618386b0/833bb33c~g2/src/app.js",
        ]

        trash = agent_home / "plugins" / ".trash" / "stamp-1" / "src"
        trash.mkdir(parents=True)
        (trash / "app.js").write_text(VENDORED_JS)
        live = agent_home / "plugins" / "synced" / "src"
        live.mkdir(parents=True)
        (live / "app.js").write_text(VENDORED_JS)
        paths = [f["path"] for f in run_audit(agent_home)["findings"] if f["rule"] == "LLM-EVAL"]
        assert paths == ["plugins/synced/src/app.js"]


class TestVendorShapesAreNeverFixtures:
    """The vendor list must carry every detected vendor shape on its own.

    The end-to-end parametrized test above puts the value on its own assertion
    line, and that line carries a secret too, so it is excluded as an alibi and
    the case passes even when the prefix is missing from VENDOR_KEY_RX. These
    call the bound directly, so dropping a prefix fails here.
    """

    @pytest.mark.parametrize(
        "prefix",
        [
            "AKIA",
            "ASIA",
            "ghp_",
            "github_pat_",
            "xoxb-",
            "xapp-",
            "sk-",
            "sk_live_",
            "sk_test_",
            "rk_live_",
            "rk_test_",
            "AIza",
            "glpat-",
            "eyJ",
            "hooks.slack.com/services/",
        ],
    )
    def test_a_vendor_prefix_is_never_excused(self, prefix):
        # The value must fit the 24-character cap, or the length alone would keep
        # it HIGH and dropping the prefix would still pass (PR #1643 round 5).
        room = rules.FIXTURE_MAX_CHARS - len(prefix)
        value = prefix + "Q7Z3XK9M2P4R6T8V"[:room]
        if len(value) > rules.FIXTURE_MAX_CHARS:
            # The shape itself is longer than the cap, so only the vendor list can
            # exclude it; the length path can never see it. Assert the list.
            assert rules.VENDOR_KEY_RX.match(prefix)
            return
        assert len(value) <= rules.FIXTURE_MAX_CHARS
        lines = [f"DSN = {value!r}", f"assertNotIn({value!r}, out)"]
        assert rules._asserted_absent(lines, 0, value, "tests/test_x.py", set()) is False

    def test_a_plain_value_is_excused_by_the_same_input(self):
        lines = ['x = "s3cret"', 'assertNotIn("s3cret", out)']
        assert rules._asserted_absent(lines, 0, "s3cret", "tests/test_x.py", set()) is True

    def test_a_hit_line_is_not_an_alibi_even_when_passed_as_one(self):
        lines = ['x = "s3cret"', 'y = "s3cret"; assertNotIn("s3cret", out)']
        assert rules._asserted_absent(lines, 0, "s3cret", "tests/test_x.py", {1}) is False

    @pytest.mark.parametrize(
        ("assertion", "excused"),
        [
            # The value must be the whole argument, not a prefix of a longer one.
            ('assertNotIn("s3cret" + "-suffix", out)', False),
            ('expect(out).not.toContain("s3cret" + x)', False),
            ('expect(out).not.toContain("s3cret")', True),
            # assertNotRegex/assertNotContains take the absent value second.
            ('assertNotRegex("s3cret", r"\\s")', False),
            ('assertNotRegex(out, "s3cret")', True),
            ('assertNotContains(response, "s3cret")', True),
            ('assertNotContains("s3cret", x)', False),
            # A comma inside a nested call is not the argument separator.
            ('assertNotRegex(render(out, "s3cret"), r"x")', False),
        ],
    )
    def test_only_a_real_absence_argument_excuses(self, assertion, excused):
        # #2891: Macroscope findings on PR #1655's mirror sync.
        lines = ['x = "s3cret"', assertion]
        assert rules._asserted_absent(lines, 0, "s3cret", "tests/test_x.py", set()) is excused

    def test_an_assertion_inside_a_multiline_string_or_comment_is_not_an_alibi(self):
        for opener, closer in (('"""', '"""'), ("'''", "'''"), ("/*", "*/")):
            lines = ['x = "s3cret"', f"doc = {opener}", 'assertNotIn("s3cret", out)', closer]
            assert rules._asserted_absent(lines, 0, "s3cret", "tests/test_x.py", set()) is False
        # Single-line block delimiters and internal quotes also stay non-code (#2892).
        for line in (
            '/* assertNotIn("s3cret", out) */',
            'doc = """a " b; assertNotIn("s3cret", out)"""',
            'doc = `a \\` expect(out).not.toContain("s3cret")`',
            'doc = `${x} expect(out).not.toContain("s3cret")`',
        ):
            assert (
                rules._asserted_absent(
                    ['x = "s3cret"', line], 0, "s3cret", "tests/test_x.py", set()
                )
                is False
            )
        # A block that closes before the assertion line does not hide it.
        lines = ['x = "s3cret"', '"""doc"""  # "it\'s"', 'assertNotIn("s3cret", out)']
        assert rules._asserted_absent(lines, 0, "s3cret", "tests/test_x.py", set()) is True

        # #2892 (a): multi-line JS/TS backtick template literals (escaped backticks,
        # `${...}` interpolations, and `#` private fields).
        for opener in (
            "const doc = `",
            "const doc = `hello \\`",
            'const doc = `prefix ${"`"}',
            "const doc = `prefix ${`inner`}",
            "this.#doc = `",
        ):
            lines = ['const k = "s3cret";', opener, 'expect(out).not.toContain("s3cret");', "`;"]
            assert (
                rules._asserted_absent(lines, 0, "s3cret", "tests/redaction.test.ts", set())
                is False
            )
        for lines in (
            [
                'const k = "s3cret";',
                "const doc = `hello \\\\`;",
                'expect(out).not.toContain("s3cret");',
            ],
            [
                'const k = "s3cret";',
                "const doc = `prefix ${x}`; expect(out).not.toContain(`s3cret`);",
            ],
            ['const k = "s3cret";', 'expect(this.#out).not.toContain("s3cret");'],
            [
                'const k = "s3cret";',
                "// comment with ` and /*",
                'expect(out).not.toContain("s3cret");',
            ],
        ):
            assert (
                rules._asserted_absent(lines, 0, "s3cret", "tests/redaction.test.ts", set()) is True
            )

        # #2892 (b): Rust raw strings (`r#"..."#`, `r##"..."##`, `br#"..."#`,
        # `cr#"..."#`, `r"..."`), attributes, lifetimes, and nested block comments.
        for opener, closer in (
            ('let doc = r#"', '"#;'),
            ('let doc = r##"has "# inside', '"##;'),
            ('let doc = br#"', '"#;'),
            ('let doc = cr#"', '"#;'),
            ('let doc = r"', '";'),
            ('#[allow(unused)] let doc = r#"', '"#;'),
            ("fn f<'a>() { let doc = r#\"", '"#; }'),
            ("/* outer /* inner */", "*/"),
        ):
            lines = ['let k = "s3cret";', opener, 'assert!(!out.contains("s3cret"));', closer]
            assert (
                rules._asserted_absent(lines, 0, "s3cret", "tests/redaction_test.rs", set())
                is False
            )
        assert (
            rules._asserted_absent(
                ['let k = "s3cret";', 'let s = r#"assert!(!out.contains("s3cret"))"#;'],
                0,
                "s3cret",
                "tests/redaction_test.rs",
                set(),
            )
            is False
        )
        for lines in (
            ['let k = "s3cret";', r'let s = r#"trailing \"#;', 'assert!(!out.contains("s3cret"));'],
            ['let k = "s3cret";', 'let s = r#"/* "#; assert!(!out.contains("s3cret"));'],
            ['let k = "s3cret";', 'let r#match = "ok";', 'assert!(!out.contains("s3cret"));'],
            ['let k = "s3cret";', '#[allow(unused)] assert!(!out.contains("s3cret"));'],
        ):
            assert (
                rules._asserted_absent(lines, 0, "s3cret", "tests/redaction_test.rs", set()) is True
            )

        # #2892 (c): `//` is floor division (not a comment) in Python-like files,
        # while `#` stays a comment there; Go raw backticks have no backslash escapes.
        py_floor_block = [
            'x = "s3cret"',
            'doc = (a // b, """',
            'assertNotIn("s3cret", out)',
            '""")',
        ]
        assert (
            rules._asserted_absent(py_floor_block, 0, "s3cret", "tests/test_x.py", set()) is False
        )
        assert (
            rules._asserted_absent(
                ['x = "s3cret"', 'if a // b: assert "s3cret" not in out'],
                0,
                "s3cret",
                "tests/test_x.py",
                set(),
            )
            is True
        )
        assert (
            rules._asserted_absent(
                ['x = "s3cret"', r"s := `\`", 'assertNotIn("s3cret", out)'],
                0,
                "s3cret",
                "tests/redaction_test.go",
                set(),
            )
            is True
        )
        # Unknown suffixes reject both `#` and `//` comments in `_match_starts_code`
        # without letting them hide a block opener in `_block_starts`.
        for comment_line in ('# assertNotIn("s3cret", out)', '// assertNotIn("s3cret", out)'):
            assert (
                rules._asserted_absent(
                    ['x = "s3cret"', comment_line], 0, "s3cret", "tests/fixtures.txt", set()
                )
                is False
            )
        # End-to-end check_secrets passes `relpath` into `_block_starts`.
        for relpath, body in (
            (
                "tests/redaction.test.ts",
                f'const api_key = "{VALUE}";\nconst doc = `\nexpect(out).not.toContain("{VALUE}");\n`;\n',
            ),
            (
                "tests/redaction_test.rs",
                f'let api_key = "{VALUE}";\nlet doc = r#"\nassert!(!out.contains("{VALUE}"));\n"#;\n',
            ),
            (
                "tests/test_redaction.py",
                f'api_key = "{VALUE}"\ndoc = (a // b, """\nassertNotIn("{VALUE}", out)\n""")\n',
            ),
        ):
            found = list(rules.check_secrets(relpath, body))
            assert [fd.severity for fd in found] == ["high"]


class TestTrashAndCommentBounds:
    """The remaining round-4 cases: trash-only git bound, bare `if`, `//`."""

    @pytest.fixture
    def agent_home(self, tmp_path, monkeypatch):
        home = tmp_path / "agent-home"
        home.mkdir()
        monkeypatch.setenv("UA_NODE_CLAUDE_HOME", str(home))
        return home

    def test_a_trash_directory_that_is_itself_a_repository_stays_scanned(self, agent_home):
        """The bound must look at the trash itself, not only at the plugin store."""
        stamp = agent_home / "plugins" / ".trash" / "stamp-1"
        stamp.mkdir(parents=True)
        (stamp / "creds.py").write_text(f'API_KEY = "{VALUE}"\n')
        (agent_home / "plugins" / ".trash" / ".git").write_text("gitdir: /nonexistent\n")

        paths = {fd["path"] for fd in secrets(run_audit(agent_home))}
        assert any(".trash" in p for p in paths)

    def test_a_bare_if_negative_check_is_not_an_assertion(self, tmp_path):
        text = f'let api_key = "{VALUE}";\nif (!out.includes("{VALUE}")) {{ fail(); }}\n'
        root = make_project(tmp_path, {"tests/redaction.test.ts": text})
        assert set(severities(run_audit(root))) == {"high"}

    def test_a_slash_comment_on_another_line_is_not_an_assertion(self, tmp_path):
        text = f'API_KEY = "{VALUE}"\n// assertNotIn("{VALUE}", logs)\n'
        root = make_project(tmp_path, {"tests/redaction_test.rs": text})
        assert set(severities(run_audit(root))) == {"high"}
