from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

from kwik_e_gate import init_repo
from kwik_e_gate.engine import boundary, fast
from kwik_e_gate.gitstate import ContentReadError, git_dir
from kwik_e_gate.init_repo import initialize, uninstall, verify_runner


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.mark.parametrize(
    ("lockfiles", "metadata", "manager", "pnpm_version"),
    [
        (["pnpm-lock.yaml"], {"packageManager": "pnpm@9.15.9"}, "pnpm", None),
        (["pnpm-lock.yaml"], {}, "pnpm", "12.11.2"),
        (["pnpm-lock.yaml", "package-lock.json"], {}, "pnpm", "12.11.2"),
        (["pnpm-lock.yaml"], {"packageManager": "npm@10.9.2"}, "pnpm", "12.11.2"),
        (["pnpm-lock.yaml"], {"packageManager": 42}, "pnpm", "12.11.2"),
        (["pnpm-lock.yaml"], {"packageManager": "pnpm@"}, "pnpm", "12.11.2"),
        (
            ["pnpm-lock.yaml"],
            {"devEngines": {"packageManager": {"name": "pnpm", "version": "10.20.0"}}},
            "pnpm",
            None,
        ),
        (["package-lock.json"], {}, "npm", None),
        ([], {}, "npm", None),
    ],
)
def test_init_workflow_installs_the_selected_javascript_manager(
    tmp_path: Path, lockfiles: list[str], metadata: dict, manager: str,
    pnpm_version: str | None,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "package.json").write_text(json.dumps({
        "name": "fixture", "scripts": {"lint": "true", "test": "true", "build": "true"},
        **metadata,
    }))
    for lockfile in lockfiles:
        (root / lockfile).write_text("{}\n")

    assert initialize(root)["status"] == "PASS"

    profile = tomllib.loads((root / ".hermes/gate.toml").read_text())
    assert {stage["argv"][0] for stage in profile["full"]} == {manager}
    workflow = yaml.safe_load((root / ".github/workflows/hermes-quality.yml").read_text())
    steps = workflow["jobs"]["full"]["steps"]
    installs = [(index, step) for index, step in enumerate(steps)
                if step.get("name") == "Install JavaScript dependencies"]
    assert len(installs) == 1
    install_index, install = installs[0]
    node_index = next(index for index, step in enumerate(steps)
                      if step.get("uses", "").startswith("actions/setup-node@"))
    assert steps[node_index]["with"]["node-version"] == "24"
    full_index = next(index for index, step in enumerate(steps)
                      if step.get("id") == "gate")
    assert node_index < install_index < full_index
    pnpm_steps = [(index, step) for index, step in enumerate(steps)
                  if step.get("uses", "").startswith("pnpm/action-setup@")]
    if manager == "pnpm":
        assert len(pnpm_steps) == 1
        pnpm_index, pnpm_setup = pnpm_steps[0]
        assert node_index < pnpm_index < install_index
        assert pnpm_setup["uses"] == (
            "pnpm/action-setup@0977fd99725f1db4007ccb2928dbb4e90d06cc86"
        )
        assert pnpm_setup["with"]["run_install"] is False
        assert pnpm_setup["with"].get("version") == pnpm_version
        assert install["run"] == "pnpm install --frozen-lockfile"
    else:
        assert not pnpm_steps
        assert install["run"] == ("npm ci" if "package-lock.json" in lockfiles else "npm install")


def test_init_python_only_workflow_does_not_install_javascript_tools(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "pyproject.toml").write_text("[project]\nname='fixture'\nversion='0'\n")

    assert initialize(root)["status"] == "PASS"

    workflow = yaml.safe_load((root / ".github/workflows/hermes-quality.yml").read_text())
    steps = workflow["jobs"]["full"]["steps"]
    assert not any(step.get("uses", "").startswith(("actions/setup-node@", "pnpm/"))
                   or step.get("name") == "Install JavaScript dependencies" for step in steps)


@pytest.mark.parametrize("event_base", ["a" * 40, "0" * 40, ""])
def test_workflow_comparison_base_at_detached_head(tmp_path: Path, event_base: str) -> None:
    git(tmp_path, "init", "-q")
    git(tmp_path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "--allow-empty", "-qm", "first")
    git(tmp_path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "--allow-empty", "-qm", "second")
    git(tmp_path, "checkout", "--detach", "-q")
    first_parent = subprocess.check_output(
        ["git", "rev-parse", "HEAD^"], cwd=tmp_path, text=True
    ).strip()
    workflow = yaml.safe_load(init_repo._workflow(tmp_path))
    steps = workflow["jobs"]["full"]["steps"]
    resolver = next(step for step in steps if step.get("id") == "gate-base")
    outputs = tmp_path / "github-output"
    subprocess.run(
        ["bash", "-ec", resolver["run"]], cwd=tmp_path, check=True,
        env={**os.environ, "EVENT_BASE": event_base, "GITHUB_OUTPUT": str(outputs)},
    )
    expected = first_parent if event_base in {"0" * 40, ""} else event_base
    assert outputs.read_text() == f"base={expected}\n"


def test_init_generates_checksum_bound_runner_and_rollback(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "pyproject.toml").write_text(
        "[project]\nname='fixture'\nversion='0'\n", encoding="utf-8"
    )
    (root / "src").mkdir()
    outcome = initialize(root)
    assert outcome["status"] == "PASS"
    manifest_path = git_dir(root) / "kwik-e-gate" / "install.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert not (root / ".hermes" / "install.json").exists()
    runner = root / ".hermes" / "hermes_gate_runner.py"
    assert manifest["runner_sha256"] == hashlib.sha256(runner.read_bytes()).hexdigest()
    assert verify_runner(root)[0]
    assert "shell" not in (root / ".hermes" / "gate.toml").read_text(encoding="utf-8")
    assert "compileall" not in (root / ".hermes" / "gate.toml").read_text(encoding="utf-8")
    assert "sys.path.insert(0, 'src')" in (root / ".hermes" / "gate.toml").read_text(
        encoding="utf-8"
    )
    workflow = (root / ".github" / "workflows" / "hermes-quality.yml").read_text(encoding="utf-8")
    assert "python3 -m pip install -e '.'" in workflow
    assert "Install the receipt CLI" not in workflow
    assert f".github/actions/kwik-e-gate@{init_repo.CORE_ACTION_REF}" in workflow
    assert "ruff" in workflow and "pytest" in workflow
    rolled_back = uninstall(root)
    assert rolled_back["status"] == "PASS"
    assert not runner.exists()


def test_init_refuses_overwrite_without_force(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / ".hermes").mkdir()
    (root / ".hermes" / "gate.toml").write_text("owner bytes\n", encoding="utf-8")
    outcome = initialize(root)
    assert outcome["status"] == "PARKED"
    assert (root / ".hermes" / "gate.toml").read_text(encoding="utf-8") == "owner bytes\n"


def test_init_refuses_dangling_integration_symlink_even_when_forced(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.symlink_to("missing-profile.toml")

    outcome = initialize(root, force=True)

    assert outcome["status"] == "PARKED"
    assert outcome["existing"] == [".hermes/gate.toml"]
    assert profile.is_symlink()
    assert not (profile.parent / "missing-profile.toml").exists()


def test_init_parks_without_manifest_when_post_write_snapshot_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_text("owner profile\n", encoding="utf-8")
    original_snapshot = init_repo.snapshot
    calls = 0

    def interrupted_snapshot(*args: object, **kwargs: object) -> dict[str, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ContentReadError("short read for generated profile")
        return original_snapshot(*args, **kwargs)

    monkeypatch.setattr(init_repo, "snapshot", interrupted_snapshot)

    outcome = initialize(root, force=True)

    assert outcome["status"] == "PARKED"
    assert "was rolled back" in outcome["reason"]
    assert profile.read_text(encoding="utf-8") == "owner profile\n"
    assert not (root / ".hermes" / "hermes_gate_runner.py").exists()
    assert not (root / ".github" / "workflows" / "hermes-quality.yml").exists()
    assert not (git_dir(root) / "kwik-e-gate" / "install.json").exists()
    assert not (git_dir(root) / "kwik-e-gate" / "baseline.json").exists()


def test_uninstall_preflights_all_targets_before_restoring_any(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_text("owner profile\n", encoding="utf-8")
    assert initialize(root, force=True)["status"] == "PASS"

    # Workflow follows the profile in manifest insertion order.  Its edit must
    # prevent restoration of the backed-up profile as well as all later work.
    workflow = root / ".github" / "workflows" / "hermes-quality.yml"
    workflow.write_text(workflow.read_text(encoding="utf-8") + "# local edit\n", encoding="utf-8")
    outcome = uninstall(root)

    assert outcome["status"] == "PARKED"
    assert profile.read_text(encoding="utf-8") != "owner profile\n"
    assert (git_dir(root) / "kwik-e-gate" / "install.json").exists()


@pytest.mark.parametrize("foreign_path", [".hermes/install.json", ".git/hermes-gate/install.json"])
def test_uninstall_preserves_manifest_without_kwik_ownership(
    tmp_path: Path, foreign_path: str,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    assert initialize(root)["status"] == "PASS"
    current = git_dir(root) / "kwik-e-gate" / "install.json"
    legacy = root / foreign_path
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_bytes(current.read_bytes())
    current.unlink()

    outcome = uninstall(root)

    assert outcome["status"] == "NOT_CONFIGURED"
    assert legacy.exists()
    assert (root / ".hermes/gate.toml").exists()
    assert initialize(root, force=True)["status"] == "PARKED"
    (root / ".hermes/gate.toml").unlink()
    (root / "app.py").write_text("answer = 1\n")
    git(root, "add", "app.py")
    assert boundary(root, "commit")["status"] == "NOT_CONFIGURED"


def test_generated_runner_and_central_fast_have_status_parity(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "pyproject.toml").write_text(
        "[project]\nname='fixture'\nversion='0'\n", encoding="utf-8"
    )
    (root / "source.py").write_text("value = 1\n", encoding="utf-8")
    assert initialize(root)["status"] == "PASS"
    central = fast(root)
    proc = subprocess.run(
        [sys.executable, str(root / ".hermes" / "hermes_gate_runner.py"), "fast"],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    generated = json.loads(proc.stdout)
    assert central["status"] == generated["status"] == "PASS"


@pytest.mark.parametrize("relative", [
    ".hermes/gate.toml",
    ".hermes/hermes_gate_runner.py",
    ".github/workflows/hermes-quality.yml",
])
@pytest.mark.parametrize("force", [False, True])
def test_init_rolls_back_truncation_before_manifest_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str, force: bool
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    target = root / relative
    if force:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"owner bytes\n")
    original_write_text = Path.write_text
    original_write_bytes = Path.write_bytes

    def truncate(path: Path) -> None:
        if path == target:
            with path.open("r+b") as handle:
                handle.truncate(1)

    def write_text(path: Path, *args: object, **kwargs: object) -> int:
        result = original_write_text(path, *args, **kwargs)
        truncate(path)
        return result

    def write_bytes(path: Path, data: bytes) -> int:
        result = original_write_bytes(path, data)
        truncate(path)
        return result

    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(Path, "write_bytes", write_bytes)

    outcome = initialize(root, force=force)

    assert outcome["status"] == "PARKED"
    assert "was rolled back" in outcome["reason"]
    for generated in (".hermes/gate.toml", ".hermes/hermes_gate_runner.py",
                      ".github/workflows/hermes-quality.yml"):
        path = root / generated
        if force and path == target:
            assert path.read_bytes() == b"owner bytes\n"
        else:
            assert not path.exists()
    state = git_dir(root) / "kwik-e-gate"
    assert not (state / "install.json").exists()
    assert not (state / "baseline.json").exists()



def test_init_preserves_existing_symlink_identity_when_forced(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    (profile.parent / "owner.toml").write_bytes(b"owner profile\n")
    profile.symlink_to("./owner.toml")

    assert initialize(root, force=True)["status"] == "PASS"
    assert profile.is_symlink()
    assert uninstall(root)["status"] == "PASS"
    assert profile.read_bytes() == b"owner profile\n"


@pytest.mark.parametrize("relative", [
    ".hermes/gate.toml",
    ".hermes/hermes_gate_runner.py",
    ".github/workflows/hermes-quality.yml",
])
def test_init_force_refuses_external_integration_symlink(tmp_path: Path, relative: str) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    external = tmp_path / "outside"
    external.write_bytes(b"owner bytes\n")
    target.symlink_to(external)

    outcome = initialize(root, force=True)

    assert outcome["status"] == "PARKED"
    assert target.is_symlink()
    assert external.read_bytes() == b"owner bytes\n"
    assert not (git_dir(root) / "kwik-e-gate" / "install.json").exists()


@pytest.mark.parametrize("relative", [
    ".hermes/gate.toml",
    ".hermes/hermes_gate_runner.py",
    ".github/workflows/hermes-quality.yml",
])
def test_uninstall_refuses_external_integration_symlink(tmp_path: Path, relative: str) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"owner bytes\n")
    assert initialize(root, force=True)["status"] == "PASS"
    generated = target.read_bytes()
    external = tmp_path / "outside"
    external.write_bytes(generated)
    target.unlink()
    target.symlink_to(external)

    outcome = uninstall(root)

    assert outcome["status"] == "PARKED"
    assert target.is_symlink()
    assert external.read_bytes() == generated
    assert (git_dir(root) / "kwik-e-gate" / "install.json").exists()


def test_uninstall_refuses_external_integration_parent(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_bytes(b"owner profile\n")
    assert initialize(root, force=True)["status"] == "PASS"
    outside = tmp_path / "outside-hermes"
    profile.parent.rename(outside)
    profile.parent.symlink_to(outside, target_is_directory=True)
    generated = (outside / "gate.toml").read_bytes()

    outcome = uninstall(root)

    assert outcome["status"] == "PARKED"
    assert (outside / "gate.toml").read_bytes() == generated
    assert (outside / "hermes_gate_runner.py").exists()
    assert (git_dir(root) / "kwik-e-gate" / "install.json").exists()


def test_init_force_refuses_external_backup_destination(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_bytes(b"owner profile\n")
    backup = git_dir(root) / "kwik-e-gate" / "install-backup" / ".hermes" / "gate.toml"
    backup.parent.mkdir(parents=True)
    external = tmp_path / "outside-backup"
    external.write_bytes(b"outside sentinel\n")
    backup.symlink_to(external)

    outcome = initialize(root, force=True)

    assert outcome["status"] == "PARKED"
    assert external.read_bytes() == b"outside sentinel\n"
    assert profile.read_bytes() == b"owner profile\n"
    assert not (git_dir(root) / "kwik-e-gate" / "install.json").exists()


def test_uninstall_refuses_symlinked_backup_source(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_bytes(b"owner profile\n")
    assert initialize(root, force=True)["status"] == "PASS"
    generated = profile.read_bytes()
    backup = git_dir(root) / "kwik-e-gate" / "install-backup" / ".hermes" / "gate.toml"
    external = tmp_path / "outside-backup"
    external.write_bytes(backup.read_bytes())
    backup.unlink()
    backup.symlink_to(external)

    outcome = uninstall(root)

    assert outcome["status"] == "PARKED"
    assert profile.read_bytes() == generated
    assert (git_dir(root) / "kwik-e-gate" / "install.json").exists()


def test_init_refuses_external_integration_parent(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    outside = tmp_path / "outside-hermes"
    outside.mkdir()
    (root / ".hermes").symlink_to(outside, target_is_directory=True)

    outcome = initialize(root)

    assert outcome["status"] == "PARKED"
    assert not (outside / "gate.toml").exists()
    assert not (git_dir(root) / "kwik-e-gate" / "install.json").exists()


def test_init_refuses_metadata_state_alias_outside_git_dir(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    state = git_dir(root) / "kwik-e-gate"
    outside = tmp_path / "outside-state"
    outside.mkdir()
    state.symlink_to(outside, target_is_directory=True)

    outcome = initialize(root)

    assert outcome["status"] == "PARKED"
    assert not (outside / "baseline.json").exists()
    assert not (outside / "install.json").exists()
    assert not (root / ".hermes" / "gate.toml").exists()


def test_verify_and_uninstall_refuse_aliased_metadata_state(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    assert initialize(root)["status"] == "PASS"
    state = git_dir(root) / "kwik-e-gate"
    outside = tmp_path / "outside-state"
    state.rename(outside)
    state.symlink_to(outside, target_is_directory=True)

    valid, _reason = verify_runner(root)
    outcome = uninstall(root)

    assert not valid
    assert outcome["status"] == "PARKED"
    assert (outside / "install.json").exists()
    assert (root / ".hermes" / "gate.toml").exists()


def test_init_refuses_aliased_baseline_state_file(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    state = git_dir(root) / "kwik-e-gate"
    state.mkdir()
    external = tmp_path / "outside-baseline"
    external.write_bytes(b"owner baseline\n")
    (state / "baseline.json").symlink_to(external)

    outcome = initialize(root)

    assert outcome["status"] == "PARKED"
    assert external.read_bytes() == b"owner baseline\n"
    assert not (state / "install.json").exists()
    assert not (root / ".hermes" / "gate.toml").exists()


def test_init_refuses_aliased_backup_directory_without_existing_targets(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    state = git_dir(root) / "kwik-e-gate"
    state.mkdir()
    outside = tmp_path / "outside-backups"
    outside.mkdir()
    (state / "install-backup").symlink_to(outside, target_is_directory=True)

    outcome = initialize(root)

    assert outcome["status"] == "PARKED"
    assert not (state / "install.json").exists()
    assert not (root / ".hermes" / "gate.toml").exists()


@pytest.mark.parametrize("tamper", ["missing", "changed"])
def test_uninstall_refuses_missing_or_altered_recorded_backup(
    tmp_path: Path, tamper: str,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_bytes(b"owner profile\n")
    assert initialize(root, force=True)["status"] == "PASS"
    generated = profile.read_bytes()
    backup = git_dir(root) / "kwik-e-gate" / "install-backup" / ".hermes" / "gate.toml"
    if tamper == "missing":
        backup.unlink()
    else:
        backup.write_bytes(b"altered backup\n")

    outcome = uninstall(root)

    assert outcome["status"] == "PARKED"
    assert profile.read_bytes() == generated
    assert (git_dir(root) / "kwik-e-gate" / "install.json").exists()


def test_uninstall_refuses_unrecorded_backup(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    assert initialize(root)["status"] == "PASS"
    profile = root / ".hermes" / "gate.toml"
    generated = profile.read_bytes()
    backup = git_dir(root) / "kwik-e-gate" / "install-backup" / ".hermes" / "gate.toml"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(b"unrecorded backup\n")

    outcome = uninstall(root)

    assert outcome["status"] == "PARKED"
    assert profile.read_bytes() == generated
    assert (git_dir(root) / "kwik-e-gate" / "install.json").exists()


def test_uninstall_rejects_manifest_traversal_before_removing_files(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    assert initialize(root)["status"] == "PASS"
    external = tmp_path / "outside"
    external.write_bytes(b"outside sentinel\n")
    manifest_path = git_dir(root) / "kwik-e-gate" / "install.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"] = {"../outside": hashlib.sha256(external.read_bytes()).hexdigest()}
    manifest_path.write_text(json.dumps(manifest))

    outcome = uninstall(root)

    assert outcome["status"] == "NOT_CONFIGURED"
    assert external.read_bytes() == b"outside sentinel\n"
    assert manifest_path.exists()


def test_uninstall_rejects_truncated_v1_manifest_without_partial_removal(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    assert initialize(root)["status"] == "PASS"
    manifest_path = git_dir(root) / "kwik-e-gate" / "install.json"
    manifest = json.loads(manifest_path.read_text())
    del manifest["files"][".hermes/hermes_gate_runner.py"]
    manifest_path.write_text(json.dumps(manifest))

    outcome = uninstall(root)

    assert outcome["status"] == "NOT_CONFIGURED"
    assert manifest_path.exists()
    assert (root / ".hermes" / "gate.toml").exists()
    assert (root / ".hermes" / "hermes_gate_runner.py").exists()
    assert (root / ".github" / "workflows" / "hermes-quality.yml").exists()


def test_repeat_force_init_preserves_original_backup_and_witness(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_bytes(b"owner profile\n")
    assert initialize(root, force=True)["status"] == "PASS"
    state = git_dir(root) / "kwik-e-gate"
    backup = state / "install-backup" / ".hermes" / "gate.toml"
    original_manifest = (state / "install.json").read_bytes()
    generated = profile.read_bytes()

    repeated = initialize(root, force=True)

    assert repeated["status"] == "PARKED"
    assert backup.read_bytes() == b"owner profile\n"
    assert (state / "install.json").read_bytes() == original_manifest
    assert profile.read_bytes() == generated
    assert uninstall(root)["status"] == "PASS"
    assert profile.read_bytes() == b"owner profile\n"


def test_uninstall_then_fresh_init_remains_reversible(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_bytes(b"owner profile\n")
    assert initialize(root, force=True)["status"] == "PASS"
    backup = git_dir(root) / "kwik-e-gate" / "install-backup" / ".hermes" / "gate.toml"
    assert uninstall(root)["status"] == "PASS"
    assert profile.read_bytes() == b"owner profile\n"
    assert not backup.exists()

    profile.unlink()
    assert initialize(root)["status"] == "PASS"
    assert uninstall(root)["status"] == "PASS"
    assert not profile.exists()


def test_init_parks_on_stale_backup_without_an_existing_target(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    backup = git_dir(root) / "kwik-e-gate" / "install-backup" / ".hermes" / "gate.toml"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"owner bytes from an older installation\n")

    outcome = initialize(root)

    assert outcome["status"] == "PARKED"
    assert backup.read_bytes() == b"owner bytes from an older installation\n"
    assert not (git_dir(root) / "kwik-e-gate" / "install.json").exists()
    assert not (root / ".hermes" / "gate.toml").exists()


def test_force_init_reuses_only_a_matching_owner_backup(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    profile = root / ".hermes" / "gate.toml"
    profile.parent.mkdir()
    profile.write_bytes(b"owner profile\n")
    backup = git_dir(root) / "kwik-e-gate" / "install-backup" / ".hermes" / "gate.toml"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"different older owner\n")

    assert initialize(root, force=True)["status"] == "PARKED"
    assert profile.read_bytes() == b"owner profile\n"
    assert backup.read_bytes() == b"different older owner\n"
    assert not (git_dir(root) / "kwik-e-gate" / "install.json").exists()

    backup.write_bytes(b"owner profile\n")
    assert initialize(root, force=True)["status"] == "PASS"
    assert uninstall(root)["status"] == "PASS"
    assert profile.read_bytes() == b"owner profile\n"
    assert not backup.exists()


def test_uninstall_refuses_external_legacy_manifest_parent(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    assert initialize(root)["status"] == "PASS"
    current = git_dir(root) / "kwik-e-gate" / "install.json"
    outside = tmp_path / "outside-hermes"
    (root / ".hermes").rename(outside)
    (outside / "install.json").write_bytes(current.read_bytes())
    current.unlink()
    (root / ".hermes").symlink_to(outside, target_is_directory=True)

    outcome = uninstall(root)

    assert outcome["status"] == "NOT_CONFIGURED"
    assert (outside / "install.json").exists()
    assert (outside / "hermes_gate_runner.py").exists()


def test_init_and_uninstall_linked_worktree_keep_git_metadata_placement(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "README.md").write_text("fixture\n")
    git(root, "add", "README.md")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture")
    linked = tmp_path / "linked"
    git(root, "worktree", "add", "--detach", str(linked))
    assert (linked / ".git").is_file()

    assert initialize(linked)["status"] == "PASS"
    assert (git_dir(linked) / "kwik-e-gate" / "install.json").exists()
    assert uninstall(linked)["status"] == "PASS"


_GO_CI = """\
name: test
on: [pull_request]
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: go vet ./...
      - name: gofmt
        run: |
          if [ -n "$(gofmt -l .)" ]; then
            exit 1
          fi
  test:
    runs-on: ubuntu-latest
    steps:
      - name: Test
        run: >-
          go test
          -v ./...
      - run: "go test -race ./..."
      - run: |
          go build \\
            -o server ./cmd/server
          # a comment line
      - run: go vet ./...
"""


def test_init_warns_when_only_builtin_checks_are_declared(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / ".github" / "workflows").mkdir(parents=True)
    git(root, "init", "-q")
    (root / "go.mod").write_text("module example.com/fixture\n")
    (root / ".github/workflows/test.yml").write_text(_GO_CI)

    outcome = initialize(root)

    assert outcome["status"] == "PASS"
    assert outcome["declared_checks"] == {"fast": ["diff-check"], "full": ["diff-check"]}
    assert len(outcome["warnings"]) == 1
    assert "PASS does not cover tests, linters, or builds" in outcome["warnings"][0]
    assert [item["command"] for item in outcome["ci_commands"]] == [
        "go vet ./...",
        'if [ -n "$(gofmt -l .)" ]; then',
        "go test -v ./...",
        "go test -race ./...",
        "go build -o server ./cmd/server",
    ]
    assert {item["workflow"] for item in outcome["ci_commands"]} == {".github/workflows/test.yml"}
    text = (root / ".hermes/gate.toml").read_text()
    assert "# .github/workflows/test.yml: go test -race ./..." in text
    profile = tomllib.loads(text)
    assert [stage["name"] for stage in profile["full"]] == ["diff-check"]


def test_init_does_not_warn_when_project_checks_are_declared(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "requirements.txt").write_text("")

    outcome = initialize(root)

    assert outcome["status"] == "PASS"
    assert "pytest" in outcome["declared_checks"]["full"]
    assert outcome["warnings"] == []
    assert outcome["ci_commands"] == []
    assert "Commands your existing CI workflows run" not in (root / ".hermes/gate.toml").read_text()


def test_init_ci_command_scan_is_bounded_and_skips_its_own_workflow(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    git(root, "init", "-q")
    (root / "requirements.txt").write_text("")
    (workflows / "hermes-quality.yml").write_text("jobs:\n  g:\n    steps:\n      - run: generated\n")
    long_command = "make " + "x" * 400
    (workflows / "a-release.yml").write_text(
        "on: release\njobs:\n  r:\n    steps:\n      - run: release-only\n"
    )
    (workflows / "ci.yaml").write_text(
        "on: [pull_request]\njobs:\n  a:\n    steps:\n"
        f"      - run: {long_command}\n"
        "      - run: lint-bell\x07\n"
        "      - run: echo skipped\n"
        "      - run: git push\n"
        "      - run: SERVER_PID=$!\n"
        "      - run: ./server &\n"
        "      - run: git diff --exit-code\n"
        "      - run: cd web && npm test\n"
        "      - run: set -e; make lint\n"
        "      - run: sudo make test\n"
        "      - run: source .venv/bin/activate && pytest\n"
        "      - run: echo done; exit 1\n"
        + "".join(f"      - run: step-{n}\n" for n in range(60))
    )
    (workflows / "notes.txt").write_text("run: not-a-workflow\n")

    outcome = initialize(root, force=True)

    assert outcome["status"] == "PASS"
    commands = [item["command"] for item in outcome["ci_commands"]]
    assert len(commands) == init_repo._CI_COMMAND_LIMIT
    assert "generated" not in commands and "not-a-workflow" not in commands
    assert "release-only" not in commands, "pull-request workflows fill the list first"
    assert commands[1:7] == [
        "lint-bell",
        "git diff --exit-code",
        "cd web && npm test",
        "set -e; make lint",
        "sudo make test",
        "source .venv/bin/activate && pytest",
    ]
    assert not {
        "echo skipped", "git push", "SERVER_PID=$!", "./server &", "echo done; exit 1",
    } & set(commands)
    assert len(commands[0]) == init_repo._CI_COMMAND_WIDTH and commands[0].endswith("…")
    assert all(ch.isprintable() for command in commands for ch in command)
    tomllib.loads((root / ".hermes/gate.toml").read_text())


def test_generated_workflow_pins_the_released_core_action(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "requirements.txt").write_text("")
    assert initialize(root)["status"] == "PASS"
    workflow = (root / ".github/workflows/hermes-quality.yml").read_text()
    assert ".github/actions/kwik-e-gate@bf301fca6bca633617d896131005b060e7c6b0c8" in workflow


@pytest.mark.parametrize(
    "name",
    [
        "ci\n[gate]\nfull_required_local = true\nreview_required = true\n#.yml",
        "ci\r\n[[full]]\r\nname = \"injected\"\r\nargv = [\"true\"]\r\n#.yml",
        "ci\x1b[2K\x0b\x0c\u2028[gate]\u2029.yml",
    ],
)
def test_unusual_workflow_file_names_cannot_add_active_toml(tmp_path: Path, name: str) -> None:
    root = tmp_path / "repo"
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    git(root, "init", "-q")
    (root / "requirements.txt").write_text("")
    try:
        (workflows / name).write_text("on: [pull_request]\njobs:\n  a:\n    steps:\n      - run: hidden-check\n")
    except OSError:
        pytest.skip("filesystem rejects this file name")
    (workflows / "ci.yml").write_text("on: [pull_request]\njobs:\n  a:\n    steps:\n      - run: visible-check\n")

    outcome = initialize(root)

    assert outcome["status"] == "PASS"
    assert outcome["ci_commands"] == [{"workflow": ".github/workflows/ci.yml", "command": "visible-check"}]
    text = (root / ".hermes/gate.toml").read_text()
    comment = text[text.index("# Commands your existing CI workflows run"):]
    assert all(line.startswith("#") for line in comment.splitlines())
    profile = tomllib.loads(text)
    assert profile["gate"]["full_required_local"] is False
    assert profile["gate"]["review_required"] is False
    assert {stage["name"] for stage in profile["full"]} <= {"ruff", "pytest"}


def test_comment_writer_keeps_unsanitized_entries_inside_comments() -> None:
    text = init_repo._ci_commands_comment([
        {"workflow": ".github/workflows/x\n[gate]\nreview_required = true", "command": "a\rb = 1\u2028c"},
    ])
    assert all(line.startswith("#") for line in text.strip("\n").splitlines())
    assert tomllib.loads(text) == {}


def test_ci_command_scan_skips_script_steps_and_heredoc_bodies() -> None:
    workflow = """jobs:
  check:
    steps:
      - name: Inline Python
        shell: python
        run: |
          import json
          print(json.dumps({}))
      - run: |
          cat > pins.txt <<'EOF'
          lintlang==0.9.0
          EOF
          python - <<-PY
          import sys
          PY
          pytest -q
        shell: bash
      - shell: node {0}
        run: console.log(1)
      - shell: bash -euo pipefail {0}
        run: make lint
      - run: go vet ./...
      - run: tr a b <<< "x"
"""
    assert init_repo._workflow_run_lines(workflow) == [
        "python - <<-PY",
        "pytest -q",
        "make lint",
        "go vet ./...",
        'tr a b <<< "x"',
    ]


def test_ci_command_scan_keeps_commands_after_a_text_that_only_looks_like_a_heredoc() -> None:
    workflow = """jobs:
  check:
    steps:
      - run: |
          echo "notes<<EOF" >> "$GITHUB_OUTPUT"
          pytest -q
          echo $((1<<4)) # no <<EOF here either
          make lint
          python - <<PY
          ruff check .
"""
    assert init_repo._workflow_run_lines(workflow) == [
        "pytest -q",
        "make lint",
        "python - <<PY",
        "ruff check .",
    ]


def test_ci_command_scan_keeps_checks_after_pipes_and_tab_separators(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    git(root, "init", "-q")
    (workflows / "checks.yml").write_text(
        "steps:\n"
        "  - run: cat openapi.yaml | npx spectral lint --stdin\n"
        '  - run: echo "$INPUT"|python validate.py\n'
        "  - run: cat input |& make test\n"
        "  - run: go test\t./...\n"
        '  - run: echo "$(cd web && npm test)"\n'
        "  - run: echo `cat api | make validate`\n"
        "  - run: echo '$(ignored | literal)'\n"
        "  - run: echo 'a|b'\n"
        '  - run: printf "a|b" | cat\n'
        "  - run: echo a\\|b\n"
        "  - run: echo ok # ignore | pytest\n"
    )
    result = initialize(root, force=True)
    expected = [
        "cat openapi.yaml | npx spectral lint --stdin",
        'echo "$INPUT"|python validate.py',
        "cat input |& make test",
        "go test ./...",
        'echo "$(cd web && npm test)"',
        "echo `cat api | make validate`",
    ]
    assert [item["command"] for item in result["ci_commands"]] == expected
    profile = (root / ".hermes/gate.toml").read_text()
    assert all(f"# .github/workflows/checks.yml: {line}\n" in profile for line in expected)
    assert not any(line in str(tomllib.loads(profile)) for line in expected)
