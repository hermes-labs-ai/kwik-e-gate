from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from kwik_e_gate import __version__, hooks
from kwik_e_gate.hooks import pre_tool_use, session_start, stop
from kwik_e_gate.init_repo import initialize


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    return root


def test_non_git_and_read_only_session_exit_immediately(tmp_path: Path) -> None:
    payload = {"cwd": str(tmp_path), "session_id": "s", "source": "startup"}
    assert session_start(payload) == {"continue": True}
    assert stop(payload) == {"continue": True}


def test_stop_is_advisory_and_reuses_receipt(tmp_path: Path, monkeypatch) -> None:
    root = repo(tmp_path)
    (root / ".hermes").mkdir()
    (root / ".hermes" / "gate.toml").write_text(
        f"""[gate]
fast_budget_seconds = 8.0
full_required_local = false
exclusions = [".git/**"]
[lintlang]
enabled = false
argv = ["lintlang", "scan", "{{files}}"]
trigger_globs = []
[review]
argv = ["coderabbit", "--agent"]
material_severities = ["critical", "major"]
material_categories = ["correctness"]
fallback_argv = []
[[fast]]
name = "pass"
argv = {json.dumps([sys.executable, "-c", "raise SystemExit(0)"])}
timeout_seconds = 1.0
globs = ["**/*"]
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    payload = {"cwd": str(root), "session_id": "s", "source": "startup"}
    session_start(payload)
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")
    first = stop({"cwd": str(root), "session_id": "s", "stop_hook_active": False})
    second = stop({"cwd": str(root), "session_id": "s", "stop_hook_active": True})
    # Advisory: the person sees the evidence; the agent is never blocked.
    assert set(first) == set(second) == {"continue", "systemMessage"}
    assert first["continue"] is second["continue"] is True
    assert first["systemMessage"].startswith(
        f"Hermes Gate PASS (kwik-e-gate {__version__}): 1 of 1 fast checks passed · inputs: 1 changed file"
        " · bytes sha256:"
    )
    assert first["systemMessage"].endswith(
        "· receipt .git/kwik-e-gate/receipts/fast.json (fresh)"
    )
    assert "(reused: same bytes as " in second["systemMessage"]
    assert not (root / ".hermes" / "receipt.json").exists()


def _profile(root: Path, name: str, code: int, globs: str = '["**/*"]') -> None:
    (root / ".hermes").mkdir()
    (root / ".hermes" / "gate.toml").write_text(
        f"""[gate]
fast_budget_seconds = 8.0
full_required_local = false
exclusions = [".git/**"]
[lintlang]
enabled = false
argv = ["lintlang", "scan", "{{files}}"]
trigger_globs = []
[review]
argv = ["coderabbit", "--agent"]
material_severities = ["critical", "major"]
material_categories = ["correctness"]
fallback_argv = []
[[fast]]
name = "{name}"
argv = {json.dumps([sys.executable, "-c", f"raise SystemExit({code})"])}
timeout_seconds = 1.0
globs = {globs}
""",
        encoding="utf-8",
    )


def _stop_after_edit(root: Path) -> dict:
    session_start({"cwd": str(root), "session_id": "s", "source": "startup"})
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")
    return stop({"cwd": str(root), "session_id": "s", "stop_hook_active": False})


def test_stop_names_the_failing_check_without_blocking(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = repo(tmp_path)
    _profile(root, "unit-tests", 1)
    output = _stop_after_edit(root)
    assert output["continue"] is True
    assert "decision" not in output
    message = output["systemMessage"]
    assert message.startswith(
        f"Hermes Gate FAIL (kwik-e-gate {__version__}): 1 of 1 fast checks run failed · inputs: 1 changed file"
    )
    assert "failed: unit-tests (exit 1)" in message
    assert message.endswith("Run kwik-e-gate fast after addressing it.")


def test_stop_distinguishes_inputs_from_check_coverage(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = repo(tmp_path)
    _profile(root, "python-only", 0, globs='["**/*.py"]')
    session_start({"cwd": str(root), "session_id": "s", "source": "startup"})
    (root / "app.py").write_text("x = 1", encoding="utf-8")
    (root / "app.js").write_text("let x = 1", encoding="utf-8")
    message = stop({"cwd": str(root), "session_id": "s", "stop_hook_active": False})["systemMessage"]
    assert "1 of 1 fast checks passed · inputs: 2 changed files" in message
    assert "checks: python-only" in message


def test_stop_keeps_status_message_when_no_check_applied(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = repo(tmp_path)
    _profile(root, "js-only", 0, globs='["**/*.js"]')
    output = _stop_after_edit(root)
    assert output == {
        "continue": True,
        "systemMessage": "Hermes Gate NOT_APPLICABLE: no commands matched changed files. "
        "Run kwik-e-gate fast after addressing it.",
    }


def test_stop_shows_linked_worktree_receipt_location(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    main = repo(tmp_path)
    (main / "README").write_text("seed\n", encoding="utf-8")
    git(main, "add", "README")
    git(main, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "seed")
    linked = tmp_path / "linked"
    git(main, "worktree", "add", "-q", str(linked))
    _profile(linked, "pass", 0)
    message = _stop_after_edit(linked)["systemMessage"]
    location = message.rsplit(" · receipt ", 1)[1].removesuffix(" (fresh)")
    assert message.startswith(f"Hermes Gate PASS (kwik-e-gate {__version__}): 1 of 1 fast checks passed")
    assert Path(location).is_absolute()
    assert Path(location).is_file()
    assert Path(location).parts[-3:] == ("kwik-e-gate", "receipts", "fast.json")


def test_pretool_blocks_real_commit_but_not_quoted_prose(tmp_path: Path) -> None:
    root = repo(tmp_path)
    assert initialize(root)["status"] == "PASS"
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "source.py")
    quoted = pre_tool_use(
        {"cwd": str(root), "tool_name": "Bash", "tool_input": {"command": "echo 'git commit -m x'"}}
    )
    blocked = pre_tool_use(
        {"cwd": str(root), "tool_name": "Bash", "tool_input": {"command": "git commit -m x"}}
    )
    assert quoted == {}
    assert blocked["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "matching fast PASS receipt" in blocked["hookSpecificOutput"]["permissionDecisionReason"]


def test_pretool_allows_push_from_never_adopted_repository(tmp_path: Path) -> None:
    """A global hook must not enroll unrelated repositories by blocking their push."""
    root = repo(tmp_path)
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")

    output = pre_tool_use(
        {"cwd": str(root), "tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
    )

    assert output == {}


def test_pretool_keeps_adopted_repository_fail_closed_when_profile_is_missing(
    tmp_path: Path,
) -> None:
    root = repo(tmp_path)
    assert initialize(root)["status"] == "PASS"
    (root / ".hermes" / "gate.toml").unlink()
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")

    output = pre_tool_use(
        {"cwd": str(root), "tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
    )

    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "kwik-e-gate init" in output["hookSpecificOutput"]["permissionDecisionReason"]


def test_non_code_commit_is_exempt_without_profile(tmp_path: Path) -> None:
    root = repo(tmp_path)
    (root / "README.md").write_text("docs\n", encoding="utf-8")
    git(root, "add", "README.md")
    output = pre_tool_use(
        {"cwd": str(root), "tool_name": "Bash", "tool_input": {"command": "git commit -m docs"}}
    )
    assert output == {}


def test_pretool_blocks_shell_wrapped_commit(tmp_path: Path) -> None:
    root = repo(tmp_path)
    assert initialize(root)["status"] == "PASS"
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "source.py")
    output = pre_tool_use(
        {
            "cwd": str(root),
            "tool_name": "Bash",
            "tool_input": {"command": "zsh -c 'git commit -m x'"},
        }
    )
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("prefix", ["time", "time -p", "/usr/bin/time -l"])
def test_pretool_blocks_timed_commit_without_receipt(tmp_path: Path, prefix: str) -> None:
    root = repo(tmp_path)
    assert initialize(root)["status"] == "PASS"
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "source.py")
    output = pre_tool_use(
        {"cwd": str(root), "tool_name": "Bash", "tool_input": {"command": f"{prefix} git commit -m x"}}
    )
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "matching fast PASS receipt" in output["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize("attached", [False, True])
def test_pretool_checks_explicit_repository_from_non_git_cwd(tmp_path: Path, attached: bool) -> None:
    root = repo(tmp_path)
    assert initialize(root)["status"] == "PASS"
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "source.py")
    options = (
        [f"--git-dir={root / '.git'}", f"--work-tree={root}"]
        if attached else ["--git-dir", str(root / ".git"), "--work-tree", str(root)]
    )
    output = pre_tool_use(
        {
            "cwd": str(tmp_path), "tool_name": "Bash",
            "tool_input": {"command": shlex.join(["git", *options, "commit", "-m", "x"])},
        }
    )
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "matching fast PASS receipt" in output["hookSpecificOutput"]["permissionDecisionReason"]


def test_pretool_preserves_never_adopted_explicit_repository_exemption(tmp_path: Path) -> None:
    root = repo(tmp_path)
    output = pre_tool_use(
        {
            "cwd": str(tmp_path), "tool_name": "Bash",
            "tool_input": {"command": shlex.join([
                "git", f"--git-dir={root / '.git'}", f"--work-tree={root}", "push", "origin", "main",
            ])},
        }
    )
    assert output == {}


@pytest.mark.parametrize("selection", ["git-dir", "subdirectory"])
def test_pretool_denies_foreign_git_metadata_instead_of_checking_wrong_repo(
    tmp_path: Path, monkeypatch, selection: str,
) -> None:
    root = repo(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    git(foreign, "init", "-q")

    def wrong_boundary(*args, **kwargs):
        pytest.fail("must not validate receipts against different Git metadata or worktree")

    monkeypatch.setattr(hooks, "boundary", wrong_boundary)
    nested = root / "nested"
    nested.mkdir()
    options = [
        f"--git-dir={foreign / '.git' if selection == 'git-dir' else root / '.git'}",
        f"--work-tree={root if selection == 'git-dir' else nested}",
    ]
    output = pre_tool_use(
        {
            "cwd": str(tmp_path), "tool_name": "Bash",
            "tool_input": {"command": shlex.join(["git", *options, "commit", "-m", "x"])},
        }
    )
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "repository context" in output["hookSpecificOutput"]["permissionDecisionReason"]


def test_pretool_resolves_linked_worktree_and_ordered_relative_c(tmp_path: Path, monkeypatch) -> None:
    root = repo(tmp_path)
    (root / "source.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "source.py")
    git(root, "-c", "core.hooksPath=/dev/null", "-c", "user.name=Test", "-c",
        "user.email=test@example.invalid", "commit", "-qm", "fixture")
    linked = tmp_path / "linked worktree"
    git(root, "worktree", "add", "--detach", str(linked))
    (linked / "nested").mkdir()
    captured: dict[str, object] = {}

    def fake_boundary(selected: Path, action: str) -> dict[str, object]:
        captured.update(root=selected, action=action)
        return {"status": "PASS"}

    monkeypatch.setattr(hooks, "boundary", fake_boundary)
    output = pre_tool_use(
        {
            "cwd": str(tmp_path), "tool_name": "Bash",
            "tool_input": {"command": shlex.join([
                "git", "-C", "linked worktree", "-C", "nested", "commit", "-m", "x",
            ])},
        }
    )
    assert output == {}
    assert captured == {"root": linked.resolve(), "action": "commit"}


def test_pretool_resolves_worktree_with_git_file(tmp_path: Path, monkeypatch) -> None:
    selected = tmp_path / "selected"
    selected.mkdir()
    metadata = tmp_path / "metadata"
    git(selected, "init", "-q", "--separate-git-dir", str(metadata))
    captured: dict[str, object] = {}

    def fake_boundary(root: Path, action: str) -> dict[str, object]:
        captured.update(root=root, action=action)
        return {"status": "PASS"}

    monkeypatch.setattr(hooks, "boundary", fake_boundary)
    output = pre_tool_use({
        "cwd": str(tmp_path), "tool_name": "Bash",
        "tool_input": {"command": shlex.join(["git", "-C", str(selected), "commit", "-m", "x"])},
    })
    assert output == {}
    assert captured == {"root": selected.resolve(), "action": "commit"}


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"])
def test_pretool_denies_inherited_repository_or_index_override(tmp_path: Path, monkeypatch, name: str) -> None:
    root = repo(tmp_path)
    monkeypatch.setenv(name, str(root / ".git"))
    output = pre_tool_use({
        "cwd": str(root), "tool_name": "Bash", "tool_input": {"command": "git commit -m x"},
    })
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "explicit native Gate boundary" in output["hookSpecificOutput"]["permissionDecisionReason"]


def test_pretool_denies_namespace_override(tmp_path: Path) -> None:
    root = repo(tmp_path)
    output = pre_tool_use({
        "cwd": str(root), "tool_name": "Bash",
        "tool_input": {"command": "git --namespace=other push origin main"},
    })
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_pretool_denies_symlink_loop_in_cwd(tmp_path: Path) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to("loop")
    output = pre_tool_use({
        "cwd": str(loop), "tool_name": "Bash",
        "tool_input": {"command": "git -C selected commit -m x"},
    })
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "repository context" in output["hookSpecificOutput"]["permissionDecisionReason"]


def test_pretool_validates_repository_selected_by_git_c(tmp_path: Path, monkeypatch) -> None:
    outer = repo(tmp_path)
    selected = tmp_path / "selected"
    selected.mkdir()
    git(selected, "init", "-q")
    captured: dict[str, object] = {}

    def fake_boundary(root: Path, action: str) -> dict[str, object]:
        captured.update(root=root, action=action)
        return {"status": "PASS"}

    monkeypatch.setattr(hooks, "boundary", fake_boundary)
    output = pre_tool_use(
        {
            "cwd": str(outer),
            "tool_name": "Bash",
            "tool_input": {"command": shlex.join(["git", "-C", str(selected), "commit", "-m", "x"])},
        }
    )
    assert output == {}
    assert captured == {"root": selected.resolve(), "action": "commit"}


def test_pretool_safely_denies_unresolvable_git_c_repository(tmp_path: Path) -> None:
    outer = repo(tmp_path)
    output = pre_tool_use(
        {
            "cwd": str(outer),
            "tool_name": "Bash",
            "tool_input": {"command": "git -C does-not-exist push origin main"},
        }
    )
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "selected by git -C" in output["hookSpecificOutput"]["permissionDecisionReason"]
