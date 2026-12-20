#!/usr/bin/env python3
"""Check new commits for private identities in the public repository.

Checks authors, committers, and Co-authored-by trailers. The report names a
commit and the field, and never prints the name or address.

Refused: any Gmail address, and the operator's personal identifiers - the
full name (one half directly followed by the other) or the handle - in a name
or an address. GitHub noreply identities are exempt.

The operator's own address is accepted in the author and committer email
fields (2026-11-27): a merge commit GitHub creates carries the account
identity, so a landing that goes through a pull request must not be refused
for it. A Co-authored-by trailer claiming that identity is still a finding,
because a merge never adds one.

The identifiers are matched by SHA-256 digest, so this public repository
holds neither them nor fragments of them. A value is lowercased and reduced to
its [a-z0-9] characters, and every window of each identifier's length is
hashed, so a value split by separators or embedded in a longer one is still
caught. The digests are unsalted and the identifiers short: that stops a code
search, not a dictionary guess. ``--digests FILE`` swaps in a test digest set
(JSON, one ``{"role", "sha256", "length"}`` entry per role); a malformed set
exits 2.

    check_public_commit_identity.py --base BASE --head HEAD [--root DIR] [--digests FILE]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PUBLIC_PATTERNS = (("gmail", re.compile(r"@gmail[.]com\b", re.IGNORECASE)),)
_COAUTHOR = re.compile(
    r"^co-authored-by:\s*(.*?)\s*(?:<([^>]+)>)?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_NOREPLY = re.compile(
    r"(?:@users\.noreply\.github\.com|noreply@github\.com|web-flow@github\.com)$",
    re.IGNORECASE,
)
# A pull_request run sets GITHUB_REF to the pull request's merge or head ref.
_PULL_REF = re.compile(r"refs/pull/([0-9]+)/(?:merge|head)")


def _exempt(name: str, email: str) -> bool:
    return bool(email) and _NOREPLY.search(email.strip()) is not None


ROLES = ("first", "surname", "handle")
_GMAIL_DOMAIN = "gmail.com"


@dataclass(frozen=True)
class Digest:
    role: str
    sha256: str
    length: int


# SHA-256 of each lowercased identifier, and its length (the windows need it).
PRODUCTION_DIGESTS = (
    Digest("first", "502913bfdd49eab564282dff101e6d167321237eeec66eedb2a438ed80fdeaa0", 7),
    Digest("surname", "a25be3d17f24e033661d6ac381238c9b5cfaff71d76445fd03a052e273136989", 7),
    Digest("handle", "aa0165ead8d8e111bb0dfb56135ee11c107a6be7b9870c1a0bfdd446ae1d97f7", 7),
)
_HEX64 = re.compile(r"[0-9a-f]{64}")


def validate_digests(value: object) -> tuple[Digest, ...]:
    """Exactly one well-formed entry per role, or ValueError: never a silent pass."""
    if not isinstance(value, list) or len(value) != len(ROLES):
        raise ValueError(f"digest set must be a list of {len(ROLES)} entries")
    out = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("digest entry must be an object")
        role, hexdigest, length = entry.get("role"), entry.get("sha256"), entry.get("length")
        if role not in ROLES or any(d.role == role for d in out):
            raise ValueError("digest set needs one first, surname and handle entry")
        if not isinstance(hexdigest, str) or not _HEX64.fullmatch(hexdigest):
            raise ValueError("digest must be 64 lowercase hex")
        if type(length) is not int or not 3 <= length <= 64:
            raise ValueError("digest length must be an integer from 3 to 64")
        out.append(Digest(role, hexdigest, length))
    return tuple(out)


def load_digests(path: Path) -> tuple[Digest, ...]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read the digest set") from exc
    return validate_digests(data)


def sample_digests(first: str, surname: str, handle: str) -> tuple[Digest, ...]:
    """A test digest set built from neutral sample tokens."""
    return tuple(
        Digest(role, hashlib.sha256(value.lower().encode()).hexdigest(), len(value))
        for role, value in zip(ROLES, (first, surname, handle), strict=True)
    )


def _compact(text: str) -> str:
    """Lowercase [a-z0-9] characters of ``text``, joined across everything else."""
    return "".join(c for c in text.lower() if c.isascii() and c.isalnum())


class Matcher:
    """Finds the identifiers in a value by hashing every window of their lengths."""

    def __init__(self, digests: tuple[Digest, ...]) -> None:
        self._by_length: dict[int, dict[str, str]] = {}
        self._length = {d.role: d.length for d in digests}
        for d in digests:
            self._by_length.setdefault(d.length, {})[d.sha256] = d.role

    def _hits(self, text: str) -> list[tuple[int, str]]:
        chars = _compact(text)
        hits = []
        for length, bucket in self._by_length.items():
            for i in range(len(chars) - length + 1):
                role = bucket.get(hashlib.sha256(chars[i : i + length].encode()).hexdigest())
                if role:
                    hits.append((i, role))
        return hits

    def category(self, text: str) -> str | None:
        """``name`` for the full name, ``handle`` for the handle, else None."""
        hits = self._hits(text)
        starts = set(hits)
        for pos, role in hits:
            other = {"first": "surname", "surname": "first"}.get(role)
            if other and (pos + self._length[role], other) in starts:
                return "name"
        return "handle" if any(role == "handle" for _, role in hits) else None

    def is_exactly(self, text: str, role: str) -> bool:
        """True when ``text``, lowercased, is exactly the identifier of ``role``."""
        lower = text.lower()
        bucket = self._by_length.get(len(lower), {})
        return bucket.get(hashlib.sha256(lower.encode()).hexdigest()) == role


def _operator_identity(email: str, matcher: Matcher) -> bool:
    """True for the operator's own address, which commit metadata may carry."""
    local, at, domain = email.strip().lower().rpartition("@")
    return bool(at) and domain == _GMAIL_DOMAIN and matcher.is_exactly(local, "handle")


def _findings(
    name: str,
    email: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    matcher: Matcher,
) -> list[tuple[str, str]]:
    """Field and category for a name/email pair, with no raw identity data."""
    found = []
    for category, pattern in patterns:
        if category != "gmail" and pattern.search(name):
            found.append(("name", category))
        elif pattern.search(email):
            found.append(("email", category))
    # The identifiers, once per field, unless a pattern already reported it.
    for field, value in (("name", name), ("email", email)):
        category = matcher.category(value) if value else None
        if category and not any(f == field for f, _ in found):
            found.append((field, category))
    return found


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=False,
        capture_output=True,
        text=True,
    )


def _prepare_range(root: Path, base: str, head: str) -> subprocess.CompletedProcess[str]:
    # GitHub sends an all-zero before SHA on the first push to a branch.
    first_push = len(base) in (40, 64) and not base.strip("0")
    rev = head if first_push else f"{base}..{head}"
    listed = _git(root, "rev-list", "--reverse", "--end-of-options", rev, "--")
    if listed.returncode == 0 or first_push:
        return listed
    # A shallow checkout or force push may not carry the previous commit.
    _git(root, "fetch", "--no-tags", "--deepen=200", "origin")
    _git(root, "fetch", "--no-tags", "origin", base)
    # A fork's head is on no branch of origin, only under the pull request's ref.
    pull = _PULL_REF.fullmatch(os.environ.get("GITHUB_REF", ""))
    if pull:
        _git(root, "fetch", "--no-tags", "origin", f"refs/pull/{pull[1]}/head")
    return _git(root, "rev-list", "--reverse", "--end-of-options", rev, "--")


def check_range(
    root: Path,
    base: str,
    head: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...] = PUBLIC_PATTERNS,
    digests: tuple[Digest, ...] = PRODUCTION_DIGESTS,
) -> list[str]:
    """``sha field category`` lines for every private identity in the range."""
    matcher = Matcher(validate_digests([vars(d) for d in digests]))
    listed = _prepare_range(root, base, head)
    if listed.returncode != 0:
        raise RuntimeError("cannot list commits in the requested range")
    offenses: list[str] = []
    for sha in (line for line in listed.stdout.splitlines() if line):
        meta = _git(root, "log", "-1", "--format=%an%n%ae%n%cn%n%ce%n%B", sha)
        if meta.returncode != 0:
            raise RuntimeError(f"cannot read commit {sha[:12]}")
        name_a, email_a, name_c, email_c, body = (meta.stdout.split("\n", 4) + [""] * 5)[:5]
        for role, name, email in (("author", name_a, email_a), ("committer", name_c, email_c)):
            if _exempt(name, email):
                continue
            # The allowance covers the address value, not the whole identity: a
            # name on the same commit is still checked and still reported.
            operator_email = _operator_identity(email, matcher)
            for field, category in _findings(name, email, patterns, matcher):
                if operator_email and field == "email":
                    continue
                offenses.append(f"{sha} {role}-{field} {category}")
        for match in _COAUTHOR.finditer(body):
            co_name, co_email = match.group(1) or "", match.group(2) or ""
            if _exempt(co_name, co_email):
                continue
            for _, kind in _findings(co_name, co_email, patterns, matcher):
                offenses.append(f"{sha} co-authored-by {kind}")
    return offenses


def main(
    argv: list[str] | None = None,
    *,
    patterns: tuple[tuple[str, re.Pattern[str]], ...] = PUBLIC_PATTERNS,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--digests", type=Path, help="a test digest set (JSON)")
    args = parser.parse_args(argv)
    if any(ref.startswith("-") for ref in (args.base, args.head)):
        parser.error("base and head must name commits")
    try:
        digests = load_digests(args.digests) if args.digests else PRODUCTION_DIGESTS
    except ValueError as exc:
        print(f"commit identity: {exc}", file=sys.stderr)
        return 2
    try:
        offenses = check_range(args.root.resolve(), args.base, args.head, patterns, digests)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not offenses:
        print("commit identity: clean")
        return 0
    print(f"commit identity: {len(offenses)} private identit{'y' if len(offenses) == 1 else 'ies'}")
    for line in offenses:
        print(line)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
