"""Tests for scripts/check_public_commit_identity.py.

The public repository may carry the operator's own address in commit metadata:
a merge commit GitHub creates is authored with the merging account's identity,
which the operator accepted on 2026-11-27. That is an author/committer allowance and
nothing more - any other Gmail address, and a Co-authored-by trailer claiming
the operator identity, stay findings.

Each test builds a throwaway repository with crafted GIT_AUTHOR_* and
GIT_COMMITTER_* values, the same way tests/test_check_commit_identity.py does.
Every case runs against a digest set built from neutral sample tokens, so the
real identifiers never appear here, whole or in pieces.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_public_commit_identity as guard  # noqa: E402

ROOT = SCRIPTS.parent
FIRST, SURNAME, HANDLE = "zzsamplefirst", "zzsamplelast", "zzsamplehandle"
SAMPLE = guard.sample_digests(FIRST, SURNAME, HANDLE)
# The domain is split so this tracked file holds no Gmail address.
GMAIL = "@" + "gmail.com"
OPERATOR = HANDLE + GMAIL
OTHER = "someoneelse" + GMAIL
GOOD = ("anonb3ll", "anonb3ll@pm.me")
GITHUB = ("GitHub", "noreply@github.com")


def _env(home: Path) -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("GIT_", "UA_COMMIT_", "UA_OPERATOR_")) and k != "UA_AGENT_LABELS"
    } | {
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }


def _commit(
    path: Path,
    message: str,
    *,
    author: tuple[str, str] = GOOD,
    committer: tuple[str, str] = GOOD,
    body: str = "",
) -> str:
    env = _env(path.parent) | {
        "GIT_AUTHOR_NAME": author[0],
        "GIT_AUTHOR_EMAIL": author[1],
        "GIT_COMMITTER_NAME": committer[0],
        "GIT_COMMITTER_EMAIL": committer[1],
    }
    cmd = ["git", "commit", "-q", "--allow-empty", "-m", message]
    if body:
        cmd += ["-m", body]
    subprocess.run(cmd, cwd=path, check=True, env=env)
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=path, check=True, env=env, capture_output=True, text=True
    )
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, env=_env(tmp_path))
    _commit(path, "base")
    subprocess.run(["git", "tag", "base"], cwd=path, check=True, env=_env(tmp_path))
    return path


def _offenses(path: Path, sha: str = "HEAD") -> list[str]:
    return guard.check_range(path, "base", sha, digests=SAMPLE)


def test_clean_range_reports_nothing(repo: Path) -> None:
    _commit(repo, "plain commit")
    assert _offenses(repo) == []


def test_operator_author_is_accepted(repo: Path) -> None:
    """A merge commit GitHub creates: the operator authors, GitHub commits."""
    _commit(
        repo,
        "Merge pull request #1 from anonb3ll/topic",
        author=("Ant", OPERATOR),
        committer=GITHUB,
    )
    assert _offenses(repo) == []


def test_operator_committer_is_accepted(repo: Path) -> None:
    _commit(repo, "merged by the account", committer=("Ant", OPERATOR))
    assert _offenses(repo) == []


def test_another_gmail_author_is_still_a_finding(repo: Path) -> None:
    sha = _commit(repo, "planted", author=("Builder", OTHER))
    offenses = _offenses(repo)
    assert offenses == [f"{sha} author-email gmail"]
    assert OTHER not in " ".join(offenses)


def test_operator_look_alike_is_still_a_finding(repo: Path) -> None:
    """The allowance is exact: a +tag variant is a different string."""
    sha = _commit(repo, "tagged", author=("Ant", OPERATOR.replace("@", "+work@")))
    assert _offenses(repo) == [f"{sha} author-email gmail"]


def test_operator_address_with_a_longer_tail_is_still_a_finding(repo: Path) -> None:
    """The allowance is an equality: a startswith test would accept this one."""
    sha = _commit(repo, "tail", author=("Builder", OPERATOR + ".attacker.example"))
    assert _offenses(repo) == [f"{sha} author-email gmail"]


def test_operator_address_inside_a_longer_local_part_is_still_a_finding(repo: Path) -> None:
    """A substring test would accept this one, so the match must be whole-value."""
    sha = _commit(repo, "inner", author=("Builder", "x" + OPERATOR))
    assert _offenses(repo) == [f"{sha} author-email gmail"]


def test_operator_in_a_coauthor_trailer_is_still_a_finding(repo: Path) -> None:
    """A merge never adds a Co-authored-by, so claiming it is not a landing."""
    sha = _commit(repo, "merge", body=f"Co-authored-by: Ant <{OPERATOR}>")
    assert _offenses(repo) == [f"{sha} co-authored-by gmail"]


def test_operator_address_does_not_exempt_the_name_field(repo: Path) -> None:
    """The allowance is the address value, not the whole identity on that commit."""
    patterns = (
        ("gmail", re.compile(r"@gmail[.]com\b", re.IGNORECASE)),
        ("host", re.compile(r"internal-host")),
    )
    sha = _commit(repo, "named", author=("internal-host", OPERATOR))
    assert guard.check_range(repo, "base", sha, patterns, SAMPLE) == [f"{sha} author-name host"]


def _digest_file(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "digests.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _main(repo: Path, digests: Path) -> int:
    args = ["--base", "base", "--head", "HEAD", "--root", str(repo), "--digests", str(digests)]
    return guard.main(args)


def test_fork_pr_head_is_fetched_by_its_pull_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A depth-1 checkout of a fork PR's merge commit has neither parent.

    The base comes back from a branch of the origin. The fork's head is on no
    branch there, only under the pull request's own ref.
    """
    env = _env(repo.parent) | {
        "GIT_AUTHOR_NAME": GOOD[0],
        "GIT_AUTHOR_EMAIL": GOOD[1],
        "GIT_COMMITTER_NAME": GOOD[0],
        "GIT_COMMITTER_EMAIL": GOOD[1],
    }

    def git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, env=env, capture_output=True)

    git(repo, "checkout", "-q", "-b", "fork")
    head = _commit(repo, "from a fork", author=("Builder", OTHER))
    git(repo, "update-ref", "refs/pull/7/head", head)
    git(repo, "checkout", "-q", "--detach", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "synthetic merge", "fork")
    git(repo, "update-ref", "refs/pull/7/merge", "HEAD")
    git(repo, "branch", "-q", "-D", "fork")

    checkout = repo.parent / "checkout"
    git(repo.parent, "init", "-q", str(checkout))
    git(checkout, "remote", "add", "origin", repo.as_uri())
    git(checkout, "fetch", "-q", "--depth=1", "origin", "refs/pull/7/merge")
    git(checkout, "checkout", "-q", "FETCH_HEAD")
    base = subprocess.run(
        ["git", "rev-parse", "main"], cwd=repo, check=True, env=env, capture_output=True, text=True
    ).stdout.strip()

    monkeypatch.setenv("GITHUB_REF", "refs/pull/7/merge")
    assert guard.check_range(checkout, base, head) == [f"{head} author-email gmail"]


def test_main_exits_nonzero_and_prints_no_address(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "planted", author=(f"Zz{FIRST[2:]} Zz{SURNAME[2:]}", OTHER))
    digests = _digest_file(tmp_path, [vars(d) for d in SAMPLE])
    assert _main(repo, digests) == 1
    out = capsys.readouterr().out
    assert "author-email" in out and "author-name name" in out
    assert OTHER not in out
    assert "zzsample" not in out.lower()


@pytest.mark.parametrize(
    ("name", "email", "expected"),
    [
        ("Zzsamplefirst Zzsamplelast", "anonb3ll@pm.me", "author-name name"),
        ("zzsample-last, zzsample.first", "anonb3ll@pm.me", "author-name name"),
        ("zzsample.handle", "anonb3ll@pm.me", "author-name handle"),
        ("Builder", "x.zzsample-handle@example.org", "author-email handle"),
        ("Builder", "zzsamplefirst.zzsamplelast@example.org", "author-email name"),
        ("Zzsamplefirst Zzsamplelast", OPERATOR, "author-name name"),
    ],
)
def test_identifiers_are_found_split_or_embedded(
    repo: Path, name: str, email: str, expected: str
) -> None:
    """The full name or the handle, in a name or a non-Gmail address, split or not."""
    sha = _commit(repo, "named", author=(name, email))
    assert _offenses(repo) == [f"{sha} {expected}"]


@pytest.mark.parametrize(
    ("author", "body"),
    [
        (("Zzsamplefirst", "anonb3ll@pm.me"), ""),
        (("Zzsamplefirst Zzsamplelast", f"7+{HANDLE}@users.noreply.github.com"), ""),
        (GOOD, f"Co-authored-by: Zzsamplefirst Zzsamplelast <1+{HANDLE}@users.noreply.github.com>"),
        (("Ant", OPERATOR.upper()), ""),
    ],
)
def test_allowed_identities_still_pass(repo: Path, author: tuple[str, str], body: str) -> None:
    """One half of the name, a noreply identity and the upper-case operator address."""
    _commit(repo, "allowed", author=author, body=body)
    assert _offenses(repo) == []


@pytest.mark.parametrize(
    "data",
    [
        [],
        "not a list",
        [{"role": "first", "sha256": "0" * 64, "length": 7}],
        [{"role": r, "sha256": "0" * 64, "length": 2} for r in guard.ROLES],
        [{"role": "first", "sha256": "0" * 64, "length": 7} for _ in guard.ROLES],
        [{"role": r, "sha256": "X" * 64, "length": 7} for r in guard.ROLES],
    ],
)
def test_malformed_digest_set_exits_2(repo: Path, tmp_path: Path, data: object) -> None:
    _commit(repo, "planted", author=("Builder", OTHER))
    assert _main(repo, _digest_file(tmp_path, data)) == 2


def test_unreadable_digest_file_exits_2(repo: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    assert _main(repo, bad) == 2
    assert _main(repo, tmp_path / "missing.json") == 2


def test_production_digests_are_well_formed() -> None:
    assert guard.validate_digests([vars(d) for d in guard.PRODUCTION_DIGESTS])


def test_gate_sources_hold_no_identifier() -> None:
    """The gate, this suite and the workflow carry no identifier, whole or split."""
    matcher = guard.Matcher(guard.PRODUCTION_DIGESTS)
    for rel in (
        "scripts/check_public_commit_identity.py",
        "tests/test_check_public_commit_identity.py",
        ".github/workflows/public-commit-identity.yml",
    ):
        for lineno, line in enumerate((ROOT / rel).read_text(encoding="utf-8").splitlines(), 1):
            assert matcher.category(line) is None, f"{rel}:{lineno}"
            assert not matcher._hits(line), f"{rel}:{lineno}"


def test_workflow_still_runs_the_gate() -> None:
    """Removing the step, or commenting it out, fails here."""
    workflow = ROOT / ".github/workflows/public-commit-identity.yml"
    live = [
        line
        for line in workflow.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    runs = [line for line in live if "scripts/check_public_commit_identity.py" in line]
    assert any(
        re.search(r"run:\s*python3 -I -S scripts/check_public_commit_identity\.py --base ", line)
        for line in runs
    ), "public-commit-identity.yml no longer runs the gate"
    assert not any("--digests" in line for line in runs), "CI must use the production digests"
