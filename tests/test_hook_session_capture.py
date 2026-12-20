"""The Claude Code SessionEnd capture hook (tasks #813, #3066).

On a hub that serves /api/session-capture the hook only posts there. On a hub
that does not (the Rust hub answers 404/405/501), it saves a plain note through
``memory_save``: no model summary, keyed for idempotency on the session id.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "hook_session_capture", REPO_ROOT / "scripts" / "hook_session_capture.py"
)
hook = importlib.util.module_from_spec(spec)
sys.modules["hook_session_capture"] = hook
spec.loader.exec_module(hook)

SESSION = "5f0c2a8e-1d3b-4c55-9a77-0e2b6c1d9f10"


def _transcript(tmp_path: Path, entries: list[dict]) -> str:
    p = tmp_path / f"{SESSION}.jsonl"
    p.write_text("\n".join(json.dumps(e) for e in entries) + "\nnot json\n", encoding="utf-8")
    return str(p)


def _assistant(*blocks: dict) -> dict:
    return {"type": "assistant", "message": {"content": list(blocks)}}


@pytest.fixture
def data(tmp_path: Path) -> dict:
    tp = _transcript(
        tmp_path,
        [
            _assistant({"type": "text", "text": "first answer"}),
            {"type": "user", "message": {"content": "thanks"}},
            _assistant({"type": "text", "text": "Landed the fix; PR is green."}),
            _assistant({"type": "tool_use", "name": "Bash", "input": {}}),
        ],
    )
    return {
        "session_id": SESSION,
        "transcript_path": tp,
        "cwd": str(tmp_path / "repo" / ".worktrees" / "task-3066"),
        "reason": "prompt_input_exit",
    }


def test_closing_summary_takes_the_last_assistant_text(data: dict) -> None:
    assert hook.closing_summary(data["transcript_path"]) == "Landed the fix; PR is green."
    long = hook.closing_summary(data["transcript_path"], limit=10)
    assert len(long) == 10 and long.endswith("…")
    assert hook.closing_summary("/nonexistent/transcript.jsonl") == ""


def test_plain_note_names_the_session_task_and_closing_message(
    data: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "git_branch", lambda cwd: "Desktop_Agent1/task-3066")
    note = hook.plain_note(data, now=datetime(2026, 12, 16, 18, 0, tzinfo=UTC))
    assert note is not None
    assert note["idempotency_key"].startswith(f"session-capture:{SESSION}:")
    assert note["tags"] == ["session-capture", "project:repo", "task:3066"]
    assert note["title"] == "Session repo (Desktop_Agent1/task-3066) 2026-12-16"
    assert f"- session: {SESSION}" in note["content"]
    assert "- task: #3066" in note["content"]
    assert note["content"].endswith("Landed the fix; PR is green.")
    assert "author" not in note  # the hub stamps the verified caller


def test_plain_note_skips_a_session_with_no_assistant_text(tmp_path: Path) -> None:
    tp = _transcript(tmp_path, [{"type": "user", "message": {"content": "hi"}}])
    assert hook.plain_note({"transcript_path": tp, "cwd": str(tmp_path)}) is None


@pytest.mark.parametrize(
    ("status", "fell_back"),
    [(200, False), (502, False), (None, False), (404, True), (405, True), (501, True)],
)
def test_capture_saves_a_plain_note_only_where_capture_is_not_served(
    data: dict, monkeypatch: pytest.MonkeyPatch, status: int | None, fell_back: bool
) -> None:
    calls: list[tuple[str, dict]] = []

    def fake_post(url: str, token: str, body: dict, timeout: float = 90) -> int | None:
        calls.append((url, body))
        return status if url.endswith(hook.CAPTURE_PATH) else 200

    monkeypatch.setattr(hook, "_post", fake_post)
    monkeypatch.setattr(hook, "git_branch", lambda cwd: "")
    hook.capture("http://hub:8765", "Bearer x", data)
    assert calls[0][0] == "http://hub:8765/api/session-capture"
    assert calls[0][1]["project"] == "task-3066"  # the Python hub's request is unchanged
    if fell_back:
        assert [u for u, _ in calls[1:]] == ["http://hub:8765/api/tools/memory_save"]
        assert calls[1][1]["idempotency_key"].startswith(f"session-capture:{SESSION}:")
    else:
        assert len(calls) == 1


def test_a_replay_keeps_its_key_and_a_resumed_session_gets_a_new_one(
    data: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "git_branch", lambda cwd: "")
    first = hook.plain_note(data)["idempotency_key"]
    assert hook.plain_note(data)["idempotency_key"] == first  # the same end replayed
    with open(data["transcript_path"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "message": {"content": "one more thing"}}) + "\n")
        fh.write(json.dumps(_assistant({"type": "text", "text": "Done the follow-up."})) + "\n")
    resumed = hook.plain_note(data)
    assert resumed["idempotency_key"] != first
    assert resumed["idempotency_key"].startswith(f"session-capture:{SESSION}:")
    assert resumed["content"].endswith("Done the follow-up.")


def test_project_is_the_enclosing_checkout_not_the_worktree(tmp_path: Path) -> None:
    import subprocess

    repo = tmp_path / "myproj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S603,S607
    subprocess.run(  # noqa: S603
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",  # noqa: S607
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ],
        check=True,
    )
    wt = repo / ".worktrees" / "task-7"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt)], check=True)  # noqa: S603,S607
    (wt / "sub").mkdir()
    assert hook.project_name(str(repo)) == "myproj"
    assert hook.project_name(str(wt)) == "myproj"
    assert hook.project_name(str(wt / "sub")) == "myproj"
    # Outside git, the .worktrees segment is cut off by path.
    assert hook.project_name("/nowhere/proj/.worktrees/task-9") == "proj"
    assert hook.project_name("/nowhere/plain") == "plain"


def test_a_failed_fallback_save_is_logged(
    data: dict, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(hook.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(hook, "git_branch", lambda cwd: "")
    monkeypatch.setattr(
        hook,
        "_post",
        lambda url, token, body, timeout=90: 404 if url.endswith(hook.CAPTURE_PATH) else 401,
    )
    hook.capture("http://hub:8765", "Bearer x", data)
    log = (tmp_path / ".cache" / "ua-session-capture.log").read_text(encoding="utf-8")
    assert "memory_save answered 401" in log
