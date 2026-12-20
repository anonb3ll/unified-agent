#!/usr/bin/env python3
"""Claude Code SessionEnd hook -> hub session capture (tasks #813, #3066).

Reads the hook stdin JSON and POSTs {transcript_path, cwd, project} to the hub's
/api/session-capture, where the Python hub writes a model summary.

The Rust hub does not serve that route: it makes no model calls. When the route
answers 404, 405 or 501, the hook saves a plain note through the hub's
``memory_save`` tool instead. The note holds the session id, project, branch,
task and the agent's own last message, with no model rewrite (owner decision D7,
2026-12-16). The idempotency key is the session id plus the closing message, so a
replay of the same end is a no-op and a resumed session that ends again writes a
new note. A fallback save that fails is logged to
~/.cache/ua-session-capture.log.

The work runs in a detached child, so session end is never blocked and the
child outlives the parent. Best-effort throughout: any failure exits 0. Hub URL
and bearer token come from ~/.claude.json (the same unified-agent MCP
registration the session already uses), so there is no new secret.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

CAPTURE_PATH = "/api/session-capture"
MEMORY_SAVE_PATH = "/api/tools/memory_save"
# The route is not served: the Rust hub. Any other failure is not retried.
FALLBACK_STATUSES = frozenset({404, 405, 501})
MAX_SUMMARY_CHARS = 2000
_TASK_RE = re.compile(r"task[-_/](\d+)")


def _hub() -> tuple[str, str] | None:
    """The hub base URL and Authorization header value, or None."""
    try:
        cfg = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))
        entry = cfg.get("mcpServers", {}).get("unified-agent", {})
        url = entry.get("url", "")
        token = entry.get("headers", {}).get("Authorization", "")
        if not url or not token:
            return None
        return url.rsplit("/mcp", 1)[0], token
    except Exception:
        return None


def _post(url: str, token: str, body: dict, timeout: float = 90) -> int | None:
    """POST JSON; return the HTTP status, or None when the hub is unreachable."""
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - hub URL from own config
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def closing_entry(transcript_path: str, limit: int = MAX_SUMMARY_CHARS) -> tuple[str, str]:
    """The last assistant message that has any text: (text, its entry uuid or "")."""
    last, last_id = "", ""
    try:
        with open(transcript_path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "assistant":
                    continue
                content = (entry.get("message") or {}).get("content")
                if isinstance(content, str):
                    texts = [content]
                elif isinstance(content, list):
                    texts = [
                        b.get("text", "")
                        for b in content
                        if isinstance(b, dict) and b.get("type") == "text"
                    ]
                else:
                    continue
                text = "\n".join(t for t in texts if t).strip()
                if text:
                    last, last_id = text, str(entry.get("uuid") or "")
    except OSError:
        return "", ""
    if len(last) > limit:
        last = last[: limit - 1].rstrip() + "…"
    return last, last_id


def closing_summary(transcript_path: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    """The text of the transcript's last assistant message that has any text."""
    return closing_entry(transcript_path, limit)[0]


def git_branch(cwd: str) -> str:
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def project_name(cwd: str) -> str:
    """The enclosing project checkout's name, not a worktree's directory name.

    A worktree's git common dir is the main checkout's ``.git``, so its parent
    names the project. Outside git, a ``.worktrees/<name>`` segment is cut off.
    """
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        common = out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        common = ""
    if common and Path(common).name == ".git":
        return Path(common).parent.name
    parts = Path(cwd).parts
    if ".worktrees" in parts:
        i = parts.index(".worktrees")
        if i > 0:
            return parts[i - 1]
    return Path(cwd).name or "unknown"


def task_id(branch: str, cwd: str) -> int | None:
    """A task id named by the branch or the worktree path, if any."""
    for text in (branch, cwd):
        m = _TASK_RE.search(text or "")
        if m:
            return int(m.group(1))
    return None


def plain_note(data: dict, now: datetime | None = None) -> dict | None:
    """The memory_save arguments for a session, or None when there is nothing to save."""
    transcript_path = data.get("transcript_path") or ""
    cwd = data.get("cwd") or ""
    summary, entry_id = closing_entry(transcript_path) if transcript_path else ("", "")
    if not summary:
        return None
    session_id = str(data.get("session_id") or Path(transcript_path).stem)
    project = project_name(cwd) if cwd else "unknown"
    # One note per closing message: a replay of the same end is a no-op, and a
    # resumed session that ends again with a new message writes a new note.
    closing = hashlib.sha256((entry_id or summary).encode("utf-8")).hexdigest()[:16]
    branch = git_branch(cwd) if cwd else ""
    task = task_id(branch, cwd)
    ended = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        "Session capture (plain note, no model summary).",
        "",
        f"- session: {session_id}",
        f"- project: {project}",
    ]
    if branch:
        lines.append(f"- branch: {branch}")
    if task is not None:
        lines.append(f"- task: #{task}")
    if data.get("reason"):
        lines.append(f"- end reason: {data['reason']}")
    lines += [f"- ended: {ended}", "", "## Closing message", "", summary]
    tags = ["session-capture", f"project:{project}"]
    if task is not None:
        tags.append(f"task:{task}")
    title = f"Session {project}" + (f" ({branch})" if branch else "") + f" {ended[:10]}"
    return {
        "title": title,
        "content": "\n".join(lines),
        "tags": tags,
        "epistemic": "fact",
        "idempotency_key": f"session-capture:{session_id}:{closing}",
    }


def capture(base: str, token: str, data: dict) -> None:
    """Hand the session to the hub; save a plain note where capture is not served."""
    cwd = data.get("cwd") or ""
    status = _post(
        f"{base}{CAPTURE_PATH}",
        token,
        {
            "transcript_path": data.get("transcript_path") or "",
            "cwd": cwd,
            "project": Path(cwd).name,
        },
    )
    if status not in FALLBACK_STATUSES:
        return
    note = plain_note(data)
    if note is None:
        return
    saved = _post(f"{base}{MEMORY_SAVE_PATH}", token, note, timeout=30)
    if saved is None or not 200 <= saved < 300:
        _record_failure(f"memory_save answered {saved} for {note['idempotency_key']}")


def _record_failure(line: str) -> None:
    """Append one line to a local log, so a silent soak is told from a failing one."""
    try:
        log = Path.home() / ".cache" / "ua-session-capture.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {line}\n")
    except OSError:
        pass


def main() -> int:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if not isinstance(data, dict) or not data.get("transcript_path") or not data.get("cwd"):
        return 0
    hub = _hub()
    if hub is None:
        return 0
    base, token = hub

    # Detach: the Python hub summarizes synchronously, so do the work in a
    # child that survives this hook returning (and Claude Code exiting).
    try:
        if os.fork() != 0:
            return 0
    except OSError:
        capture(base, token, data)  # no fork() available: run inline
        return 0
    os.setsid()
    try:
        capture(base, token, data)
    finally:
        os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
