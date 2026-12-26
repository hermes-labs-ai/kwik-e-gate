from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

from . import repo_runner
from .gitstate import ContentReadError, git_dir, repo_identity, snapshot

# Single source of truth for pinned Action versions used by the generated workflow.
# Bump here when dependabot bumps .github/workflows/hermes-quality.yml, so the generator
# and the tracked file cannot desync (see test_tracked_workflow_matches_the_generator).
ACTION_VERSIONS = {
    "checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",
    "setup-python": "5fda3b95a4ea91299a34e894583c3862153e4b97",
    "setup-node": "949feb2413d6458794dcd2491c4babbbce0c15c1",
    "setup-pnpm": "0977fd99725f1db4007ccb2928dbb4e90d06cc86",
    "upload-artifact": "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
}
# The released source behind the v0.4.0 tag, so generated CI runs the same core as
# PyPI kwik-e-gate 0.4.0. Bump it to the previous release commit when releasing.
CORE_ACTION_REF = "bf301fca6bca633617d896131005b060e7c6b0c8"
# Checks init writes for every repository. A profile with nothing else checks syntax and
# whitespace only, which `initialize` reports instead of implying project coverage.
BUILTIN_CHECKS = frozenset({"python-parse", "diff-check"})
_WORKFLOW_READ_LIMIT = 256 * 1024
_CI_COMMAND_LIMIT = 40
_CI_COMMAND_WIDTH = 200
_RUN_KEY = re.compile(r"^(?P<indent>\s*(?:-\s+)?)run:\s*(?P<value>.*)$")
_SHELL_KEYWORDS = frozenset({"fi", "done", "then", "else", "do", "esac", "{", "}"})
# Shell bookkeeping that is never a check by itself; listing it would bury the checks.
_BOOKKEEPING_WORDS = frozenset({
    ".", "brew", "cat", "cd", "chmod", "cp", "curl", "echo", "exit", "export", "gh",
    "ls", "mkdir", "mv", "printf", "rm", "set", "sleep", "source", "touch", "trap", "wget",
})
_BOOKKEEPING_GIT = frozenset({
    "add", "checkout", "commit", "config", "fetch", "pull", "push", "remote", "switch", "tag",
})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
_COMMAND_SEPARATOR = re.compile(r"&&|\|[|&]?|;")
_SHELL_KEY = re.compile(r"^(?P<indent>\s*(?:-\s+)?)shell:\s*(?P<value>\S.*)$")
# Steps with another `shell:` (python, node, a custom `perl {0}`) hold source code, not
# commands.
_COMMAND_SHELLS = frozenset({"bash", "sh", "pwsh", "powershell", "cmd"})
_HEREDOC_WORD = re.compile(r"-?\s*(['\"]?)(?P<word>[A-Za-z_][A-Za-z0-9_]*)\1")
DEFAULT_PNPM_VERSION = "12.11.2"
INTEGRATION_FILES = frozenset({
    ".hermes/gate.toml",
    ".hermes/hermes_gate_runner.py",
    ".github/workflows/hermes-quality.yml",
})


def _contained_file(base: Path, path: Path) -> bool:
    """Allow ordinary files and in-base aliases, including aliases in parents."""
    try:
        relative = path.relative_to(base)
        for depth in range(1, len(relative.parts)):
            parent = base.joinpath(*relative.parts[:depth])
            if parent.is_symlink() and not parent.is_dir():
                return False
            if parent.exists() and not parent.is_dir():
                return False
        if path.is_symlink() and not path.is_file():
            return False
        if path.exists() and not path.is_file():
            return False
        return path.resolve(strict=False).is_relative_to(base.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        return False


def _metadata_state_safe(root: Path) -> bool:
    metadata = git_dir(root)
    state = metadata / "kwik-e-gate"
    manifest = state / "install.json"
    baseline = state / "baseline.json"
    backups = state / "install-backup"
    return (
        not state.is_symlink()
        and not manifest.is_symlink()
        and not baseline.is_symlink()
        and not backups.is_symlink()
        and _contained_file(metadata, manifest)
        and _contained_file(metadata, baseline)
        and all(
            not (backups / relative).is_symlink()
            and _contained_file(metadata, backups / relative)
            for relative in INTEGRATION_FILES
        )
    )


def initialize(root: Path, *, force: bool = False, adapter: str = "native") -> dict[str, Any]:
    if adapter not in {"native", "pygate", "quick-gate"}:
        return {"status": "ERROR", "reason": f"unsupported adapter: {adapter}"}
    hermes = root / ".hermes"
    profile = hermes / "gate.toml"
    runner = hermes / "hermes_gate_runner.py"
    workflow = root / ".github" / "workflows" / "hermes-quality.yml"
    targets = [profile, runner, workflow]
    dangling = [path for path in targets if path.is_symlink() and not path.exists()]
    if dangling:
        return {
            "status": "PARKED",
            "reason": "refusing to overwrite dangling integration symlink(s); preserve them manually",
            "existing": [str(path.relative_to(root)) for path in dangling],
        }
    unsafe = [path for path in targets if not _contained_file(root, path)]
    if unsafe:
        return {
            "status": "PARKED",
            "reason": "refusing integration path outside this repository or without a regular file",
            "existing": [str(path.relative_to(root)) for path in unsafe],
        }
    existing = [path for path in targets if path.exists()]
    if existing and not force:
        return {
            "status": "PARKED",
            "reason": "refusing to overwrite existing integration; rerun with --force after review",
            "existing": [str(path.relative_to(root)) for path in existing],
        }
    try:
        preflight_snapshot = snapshot(root)
    except ContentReadError as exc:
        return {"status": "PARKED", "reason": f"cannot read complete repository bytes: {exc}"}
    if not _metadata_state_safe(root):
        return {"status": "PARKED", "reason": "Gate state leaves the Git directory"}
    if is_adopted(root):
        return {
            "status": "PARKED",
            "reason": "Gate is already installed; preserve its original backup and manifest",
        }
    backup_root = git_dir(root) / "kwik-e-gate" / "install-backup"
    metadata = git_dir(root)
    unsafe_backups = [
        backup_root / relative for relative in INTEGRATION_FILES
        if (backup_root / relative).is_symlink()
        or not _contained_file(metadata, backup_root / relative)
    ]
    if unsafe_backups:
        return {
            "status": "PARKED",
            "reason": "refusing backup path outside Git metadata or through a backup symlink",
            "existing": [str(path.relative_to(backup_root)) for path in unsafe_backups],
        }
    # An older install or interrupted rollback may have left backups behind.
    # Reuse only a byte-identical copy of a file still present in the checkout;
    # otherwise its original ownership cannot be inferred safely.
    for relative in INTEGRATION_FILES:
        backup = backup_root / relative
        if not backup.exists():
            continue
        target = root / relative
        try:
            if not target.is_file() or backup.read_bytes() != target.read_bytes():
                return {
                    "status": "PARKED",
                    "reason": f"stale backup without matching owner file: {relative}",
                }
        except OSError:
            return {"status": "PARKED", "reason": f"backup unreadable: {relative}"}
    backup_root.mkdir(parents=True, exist_ok=True)
    backup_manifest: dict[str, str] = {}
    for path in existing:
        relative = path.relative_to(root)
        destination = backup_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        backup_manifest[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()

    hermes.mkdir(parents=True, exist_ok=True)
    workflow.parent.mkdir(parents=True, exist_ok=True)
    source = Path(repo_runner.__file__).read_bytes()
    profile_text = _detected_profile(root, adapter=adapter)
    declared = tomllib.loads(profile_text)
    declared_checks = {
        table: [str(stage.get("name", "")) for stage in declared.get(table, [])]
        for table in ("fast", "full")
    }
    ci_commands = _ci_run_commands(root)
    warnings: list[str] = []
    if adapter == "native" and not (
        set(declared_checks["fast"]) | set(declared_checks["full"])
    ) - BUILTIN_CHECKS:
        warnings.append(
            "no project checks detected: the profile declares only built-in syntax and "
            "whitespace checks, so PASS does not cover tests, linters, or builds; add the "
            "commands your CI runs to .hermes/gate.toml"
        )
    if ci_commands:
        profile_text += _ci_commands_comment(ci_commands)
    intended = {
        profile: profile_text.encode("utf-8"),
        runner: source,
        workflow: _workflow(root).encode("utf-8"),
    }
    expected_hashes = {
        str(path.relative_to(root)): hashlib.sha256(content).hexdigest()
        for path, content in intended.items()
    }
    expected_snapshot = {
        str(path.relative_to(root)): (
            f"SYMLINK:{os.readlink(path)}:FILE:{expected_hashes[str(path.relative_to(root))]}"
            if path.is_symlink() else expected_hashes[str(path.relative_to(root))]
        )
        for path in targets
    }
    for path, content in intended.items():
        path.write_bytes(content)
    runner_sha = hashlib.sha256(source).hexdigest()
    manifest = {
        "schema": "hermes-gate/install-v1",
        "repository": repo_identity(root),
        "files": expected_hashes,
        "runner_sha256": runner_sha,
        "runner_version": repo_runner.RUNNER_VERSION,
        "backups": backup_manifest,
        "rollback": "kwik-e-gate uninstall-repo",
    }
    try:
        generated = snapshot(root, [str(path.relative_to(root)) for path in targets])
        if generated != expected_snapshot:
            raise ContentReadError("generated integration differs from intended bytes")
    except ContentReadError as exc:
        restored, removed, rollback_error = _rollback_generated_targets(
            root, targets, existing, backup_root
        )
        if rollback_error:
            return {
                "status": "ERROR",
                "reason": (
                    "generated integration could not be bound to complete bytes and rollback failed: "
                    f"{rollback_error}; preserve the checkout before retrying"
                ),
            }
        return {
            "status": "PARKED",
            "reason": (
                "generated integration could not be bound to complete bytes and was rolled back: "
                f"{exc}; restored {restored}, removed {removed}; recover storage, then rerun"
            ),
        }
    baseline = {"repository": repo_identity(root), "dirty": {**preflight_snapshot, **generated}}
    state_path = git_dir(root) / "kwik-e-gate" / "baseline.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(baseline, sort_keys=True) + "\n", encoding="utf-8")
    manifest_path = _install_manifest_path(root)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return {
        "status": "PASS",
        "profile": str(profile),
        "runner": str(runner),
        "runner_sha256": runner_sha,
        "workflow": str(workflow),
        "adapter_status": "NATIVE_DEFAULT" if adapter == "native" else "EXPLICIT_ADAPTER",
        "reason": "profile written; review declared commands before running; tools are not installed",
        "declared_checks": declared_checks,
        "ci_commands": ci_commands,
        "warnings": warnings,
    }


def _rollback_generated_targets(
    root: Path, targets: list[Path], existing: list[Path], backup_root: Path
) -> tuple[list[str], list[str], str | None]:
    restored: list[str] = []
    removed: list[str] = []
    existing_set = set(existing)
    if not _metadata_state_safe(root):
        return restored, removed, "Gate state leaves the Git directory"
    for target in targets:
        relative = target.relative_to(root)
        backup = backup_root / relative
        if not _contained_file(root, target):
            return restored, removed, f"unsafe restore path for {relative}"
        if target in existing_set and (
            backup.is_symlink() or not _contained_file(git_dir(root), backup)
        ):
            return restored, removed, f"unsafe backup path for {relative}"
    try:
        for target in targets:
            relative = target.relative_to(root)
            if target in existing_set:
                backup = backup_root / relative
                if not backup.is_file():
                    return restored, removed, f"missing backup for {relative}"
                shutil.copy2(backup, target)
                restored.append(str(relative))
            elif target.exists():
                target.unlink()
                removed.append(str(relative))
    except OSError as exc:
        return restored, removed, str(exc)
    return restored, removed, None


def uninstall(root: Path) -> dict[str, Any]:
    if not _metadata_state_safe(root):
        return {"status": "PARKED", "reason": "Gate state leaves the Git directory"}
    manifest_path = _install_manifest_path(root)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {"status": "NOT_CONFIGURED", "reason": "no install manifest"}
    backup_root = git_dir(root) / "kwik-e-gate" / "install-backup"
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != INTEGRATION_FILES:
        return {"status": "NOT_CONFIGURED", "reason": "malformed install manifest"}
    recorded_backups = manifest.get("backups", {})
    if (not isinstance(recorded_backups, dict)
            or any(key not in files or not isinstance(value, str)
                   for key, value in recorded_backups.items())):
        return {"status": "NOT_CONFIGURED", "reason": "malformed install backups"}

    # Never restore/remove an early target before proving that every generated
    # target is still the exact installed byte sequence.  A later local edit
    # must park the entire rollback, not leave a partially restored integration.
    planned: list[tuple[str, Path, Path]] = []
    for relative, installed_sha in files.items():
        if (not isinstance(relative, str) or relative not in INTEGRATION_FILES
                or not isinstance(installed_sha, str)):
            return {"status": "NOT_CONFIGURED", "reason": "malformed install manifest"}
        target = root / relative
        backup = backup_root / relative
        if not _contained_file(root, target):
            return {"status": "PARKED", "reason": f"unsafe installed path: {relative}"}
        if backup.is_symlink() or not _contained_file(git_dir(root), backup):
            return {"status": "PARKED", "reason": f"unsafe backup path: {relative}"}
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != installed_sha:
            return {
                "status": "PARKED",
                "reason": f"installed file changed: {relative}; preserve it manually",
            }
        planned.append((relative, target, backup))

    # An owner backup is an obligation, not an optional hint. Validate every one
    # before restoring or removing any generated file.
    for relative, _target, backup in planned:
        expected = recorded_backups.get(relative)
        if expected is None:
            if backup.exists():
                return {"status": "PARKED", "reason": f"unrecorded backup: {relative}"}
            continue
        try:
            if not backup.is_file() or hashlib.sha256(backup.read_bytes()).hexdigest() != expected:
                return {"status": "PARKED", "reason": f"backup changed: {relative}"}
        except OSError:
            return {"status": "PARKED", "reason": f"backup unreadable: {relative}"}

    restored: list[str] = []
    removed: list[str] = []
    for relative, target, backup in planned:
        if backup.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, target)
            restored.append(relative)
        elif target.exists():
            target.unlink()
            removed.append(relative)
    manifest_path.unlink(missing_ok=True)
    # The owner bytes are back in the checkout. These copies are no longer an
    # install obligation; leaving them would poison a later fresh install.
    try:
        for relative, _target, backup in planned:
            if relative in recorded_backups:
                backup.unlink()
    except OSError as exc:
        return {
            "status": "ERROR",
            "reason": f"integration restored but backup cleanup failed: {exc}",
            "restored": restored,
            "removed": removed,
        }
    return {"status": "PASS", "restored": restored, "removed": removed}


def verify_runner(root: Path) -> tuple[bool, str]:
    if not _metadata_state_safe(root):
        return False, "Gate state leaves the Git directory"
    manifest_path = _install_manifest_path(root)
    runner = root / ".hermes" / "hermes_gate_runner.py"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        actual = hashlib.sha256(runner.read_bytes()).hexdigest()
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        return False, str(exc)
    expected = str(manifest.get("runner_sha256", ""))
    return actual == expected, actual


def _javascript_package_manager(root: Path) -> str:
    return "pnpm" if (root / "pnpm-lock.yaml").exists() else "npm"


def _detected_profile(root: Path, *, adapter: str = "native") -> str:
    python = (root / "pyproject.toml").is_file() or (root / "requirements.txt").is_file()
    javascript = (root / "package.json").is_file()
    fast: list[tuple[str, list[str], float, list[str]]] = []
    full: list[tuple[str, list[str], float, list[str]]] = []
    repair: list[tuple[str, list[str], float, list[str]]] = []
    adapter_status = "NATIVE_DEFAULT" if adapter == "native" else "EXPLICIT_ADAPTER"
    reviewer = "coderabbit"
    if python:
        fast.append(
            (
                "python-parse",
                [
                    "python3",
                    "-c",
                    "import ast,pathlib,sys; [ast.parse(pathlib.Path(p).read_bytes(), filename=p) for p in sys.argv[1:]]",
                    "{files}",
                ],
                6.0,
                ["**/*.py"],
            )
        )
        if (root / "src").is_dir():
            pytest_argv = [
                "python3",
                "-c",
                "import sys; sys.path.insert(0, 'src'); import pytest; raise SystemExit(pytest.main(['-q']))",
            ]
        else:
            pytest_argv = ["python3", "-m", "pytest", "-q"]
        full.append(("pytest", pytest_argv, 180.0, ["**/*"]))
        if shutil.which("ruff"):
            fast.insert(0, ("ruff", ["ruff", "check", "{files}"], 6.0, ["**/*.py"]))
            full.insert(0, ("ruff", ["ruff", "check", "."], 60.0, ["**/*"]))
            repair.append(("ruff-fix", ["ruff", "check", "--fix", "{files}"], 8.0, ["**/*.py"]))
    if javascript:
        package = _package_scripts(root / "package.json")
        manager = _javascript_package_manager(root)
        if "lint" in package:
            fast.append(
                (
                    "lint",
                    [manager, "run", "lint"],
                    8.0,
                    ["**/*.js", "**/*.jsx", "**/*.ts", "**/*.tsx", "**/*.mjs", "**/*.cjs",
                     "**/*.vue", "**/*.svelte", "package.json", "**/*.config.*", ".eslintrc*"],
                )
            )
            full.append(("lint", [manager, "run", "lint"], 120.0, ["**/*"]))
        if "typecheck" in package:
            full.append(("typecheck", [manager, "run", "typecheck"], 120.0, ["**/*"]))
        if "test" in package:
            full.append(("test", [manager, "test"], 180.0, ["**/*"]))
        if "build" in package:
            full.append(("build", [manager, "run", "build"], 180.0, ["**/*"]))
    diff_argv = ["python3", ".hermes/hermes_gate_runner.py", "diff-check", "{files}"]
    if not full:
        full.append(("diff-check", diff_argv, 10.0, ["**/*"]))
    lines = [
        "version = 1",
        "",
        "[gate]",
        "fast_budget_seconds = 8.0",
        "full_required_local = false",
        "review_required = false",
        f'adapter_status = "{adapter_status}"',
        'exclusions = [".git/**", ".hermes/hermes_gate_runner.py", ".pytest_cache/**", ".ruff_cache/**", "**/__pycache__/**", "vendor/**", "node_modules/**", "dist/**", "build/**"]',
        "",
        "[adapter]",
        f"enabled = {'false' if adapter == 'native' else 'true'}",
        f'name = "{adapter}"',
        ("argv = []" if adapter == "native" else 'argv = ["pygate"]'
         if adapter == "pygate" else 'argv = ["npx", "--no-install", "quick-gate"]'),
        'minimum_version = ""' if adapter == "native" else 'minimum_version = "0.3.2"',
        "",
        "[lintlang]",
        f"enabled = {'true' if shutil.which('lintlang') else 'false'}",
        'argv = ["lintlang", "scan", "--format", "json", "--fail-on", "review", "{files}"]',
        'trigger_globs = ["**/AGENTS.md", "**/CLAUDE.md", "**/prompts/**", "**/*.prompt", ".codex/**", ".claude/**"]',
        "timeout_seconds = 4.0",
        'blocking_threshold = "MEDIUM"',
        "",
        "[review]",
        'provider = "coderabbit"',
        f"argv = {json.dumps([reviewer, 'review', '--agent'])}",
        "timeout_seconds = 180.0",
        'material_severities = ["critical", "major"]',
        'material_categories = ["correctness", "security", "data-loss", "concurrency", "api-contract"]',
        "fallback_argv = []",
    ]
    fast.append(("diff-check", diff_argv, 4.0, ["**/*"]))
    for table, commands in (("fast", fast), ("full", full), ("repair", repair)):
        for name, argv, timeout, globs in commands:
            lines.extend(
                [
                    "",
                    f"[[{table}]]",
                    f'name = "{name}"',
                    f"argv = {json.dumps(argv)}",
                    f"timeout_seconds = {timeout}",
                    f"globs = {json.dumps(globs)}",
                ]
            )
    return "\n".join(lines) + "\n"


def _workflow(root: Path) -> str:
    steps = [
        f"      - uses: actions/checkout@{ACTION_VERSIONS['checkout']}",
        "        with:",
        "          # The gate compares the pull request base with HEAD, so the base commit",
        "          # has to be in the checkout.",
        "          fetch-depth: 0",
        "          # The gate only reads the checkout. Do not leave the workflow token in",
        "          # .git/config where every later step and declared stage could read it.",
        "          persist-credentials: false",
        f"      - uses: actions/setup-python@{ACTION_VERSIONS['setup-python']}",
        "        with:",
        "          python-version: '3.12'",
    ]
    if (root / "pyproject.toml").is_file():
        install_target = ".[test]" if _has_test_extra(root / "pyproject.toml") else "."
        tools: list[str] = []
        if install_target == ".":
            if shutil.which("ruff"):
                tools.append("ruff")
            if shutil.which("pytest") or (root / "tests").is_dir():
                tools.append("pytest")
        tool_suffix = " " + " ".join(tools) if tools else ""
        steps.extend(
            [
                "      - name: Install project and declared gate tools",
                f"        run: python3 -m pip install -e '{install_target}'{tool_suffix}",
            ]
        )
    if (root / "package.json").is_file():
        steps.extend(
            [
                f"      - uses: actions/setup-node@{ACTION_VERSIONS['setup-node']}",
                "        with:",
                "          node-version: '24'",
            ]
        )
        if _javascript_package_manager(root) == "pnpm":
            steps.extend([
                f"      - uses: pnpm/action-setup@{ACTION_VERSIONS['setup-pnpm']}",
                "        with:",
                "          run_install: false",
            ])
            if not _declares_pnpm_version(root / "package.json"):
                steps.append(f"          version: '{DEFAULT_PNPM_VERSION}'")
            install_command = "pnpm install --frozen-lockfile"
        else:
            install_command = "npm ci" if (root / "package-lock.json").is_file() else "npm install"
        steps.extend([
            "      - name: Install JavaScript dependencies",
            f"        run: {install_command}",
        ])
    try:
        own_project = tomllib.loads((root / "pyproject.toml").read_text()).get("project", {})
    except (OSError, tomllib.TOMLDecodeError):
        own_project = {}
    if own_project.get("name") == "kwik-e-gate":
        # Exercise this repository's installed engine when gating Kwik-e-gate itself.
        steps.extend(
            [
                # A hosted checkout has no worktree, index or untracked changes, so the default
                # local scope selects nothing and every file-driven stage would report a pass
                # over zero bytes. Name the range explicitly instead.
                "      - name: Run declared full gate against the pull request range",
                "        if: github.event_name == 'pull_request'",
                "        env:",
                "          HERMES_GATE_BASE: ${{ github.event.pull_request.base.sha }}",
                '        run: kwik-e-gate run --mode full --output "$RUNNER_TEMP/kwik-e-gate-receipt.json"',
                "      - name: Run declared full gate against every committed byte",
                "        if: github.event_name != 'pull_request'",
                '        run: kwik-e-gate run --mode full --output "$RUNNER_TEMP/kwik-e-gate-receipt.json"',
            ]
        )
        receipt_path = "${{ runner.temp }}/kwik-e-gate-receipt.json"
        upload_condition = "always()"
    else:
        steps.extend([
            "      - name: Resolve the gate comparison base",
            "        id: gate-base",
            "        env:",
            "          EVENT_BASE: ${{ github.event.pull_request.base.sha || github.event.before }}",
            "        run: |",
            '          base="$EVENT_BASE"',
            '          case "$base" in',
            "            ''|0000000000000000000000000000000000000000)",
            '              base=$(git rev-parse --verify HEAD^ 2>/dev/null || true) ;;',
            "          esac",
            '          printf "base=%s\\n" "$base" >> "$GITHUB_OUTPUT"',
            "      - name: Run the declared full gate",
            f"        uses: hermes-labs-ai/kwik-e-gate/.github/actions/kwik-e-gate@{CORE_ACTION_REF}",
            "        id: gate",
            "        with:",
            "          mode: full",
            "          python-version: '3.12'",
            "          base: ${{ steps.gate-base.outputs.base }}",
        ])
        receipt_path = "${{ steps.gate.outputs.receipt-path }}"
        upload_condition = "always() && steps.gate.outputs.receipt-path != ''"
    steps.extend(
        [
            "      - name: Preserve the receipt",
            f"        if: {upload_condition}",
            f"        uses: actions/upload-artifact@{ACTION_VERSIONS['upload-artifact']}",
            "        with:",
            "          name: kwik-e-gate-receipt",
            f"          path: {receipt_path}",
            "          if-no-files-found: warn",
        ]
    )
    return "\n".join(
        [
            "name: Kwik-e-gate",
            "",
            "on:",
            "  pull_request:",
            "  push:",
            "    branches: [main]",
            "  workflow_dispatch:",
            "",
            "permissions:",
            "  contents: read",
            "",
            "jobs:",
            "  full:",
            "    runs-on: ubuntu-latest",
            "    steps:",
            *steps,
            "",
        ]
    )


def _declares_pnpm_version(path: Path) -> bool:
    try:
        package = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(package, dict):
        return False
    manager = package.get("packageManager")
    if isinstance(manager, str) and manager.startswith("pnpm@") and manager[5:].strip():
        return True
    engines = package.get("devEngines")
    declared = engines.get("packageManager") if isinstance(engines, dict) else None
    return (
        isinstance(declared, dict)
        and declared.get("name") == "pnpm"
        and isinstance(declared.get("version"), str)
        and bool(declared["version"].strip())
    )


def _package_scripts(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    scripts = raw.get("scripts", {}) if isinstance(raw, dict) else {}
    return scripts if isinstance(scripts, dict) else {}


def _ci_run_commands(root: Path) -> list[dict[str, str]]:
    """List `run:` commands from the repository's existing GitHub workflows.

    init cannot infer every project's checks, but the commands CI already runs are the
    ones a maintainer wants to compare against. The scan is line-based because the core
    has no YAML dependency. Results are only reported and written as profile comments,
    never executed.
    """
    directory = root / ".github" / "workflows"
    if directory.is_symlink() or not directory.is_dir():
        return []
    workflows: list[tuple[bool, str, str]] = []
    for path in sorted(directory.iterdir()):
        if path.suffix not in {".yml", ".yaml"} or path.name == "hermes-quality.yml":
            continue
        if path.is_symlink() or not path.is_file() or not _contained_file(root, path):
            continue
        try:
            with path.open("rb") as handle:
                text = handle.read(_WORKFLOW_READ_LIMIT).decode("utf-8", "replace")
        except OSError:
            continue
        relative = path.relative_to(root).as_posix()
        if not relative.isprintable():
            # A file name is repository-controlled text that lands in TOML comments and
            # output; a line break or control character could escape the comment.
            continue
        # Pull-request workflows hold the checks a gate should mirror; list them first.
        workflows.append(("pull_request" not in text, relative, text))
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for _, relative, text in sorted(workflows):
        for command in _workflow_run_lines(text):
            if command in seen:
                continue
            seen.add(command)
            found.append({"workflow": relative, "command": command})
            if len(found) >= _CI_COMMAND_LIMIT:
                return found
    return found


def _workflow_run_lines(text: str) -> list[str]:
    lines = text.splitlines()
    commands: list[str] = []
    index = 0
    while index < len(lines):
        match = _RUN_KEY.match(lines[index])
        run_index = index
        index += 1
        if not match:
            continue
        value = match["value"].strip()
        key_column = len(match["indent"])
        found: list[str] = []
        if value[:1] in {"|", ">"}:
            block: list[str] = []
            while index < len(lines):
                line = lines[index]
                if line.strip() and len(line) - len(line.lstrip()) <= key_column:
                    break
                block.append(line.strip())
                index += 1
            if value.startswith(">"):
                block = [" ".join(part for part in block if part)]
            pending = ""
            for line in _drop_heredoc_bodies(block):
                line = pending + line
                if line.endswith("\\"):
                    pending = line[:-1].rstrip() + " "
                    continue
                pending = ""
                found.append(line)
            if pending:
                found.append(pending.rstrip())
        elif value:
            if len(value) > 1 and value[0] == value[-1] and value[0] in {'"', "'"}:
                value = value[1:-1]
            found.append(value)
        shell = _step_shell(lines, run_index, key_column)
        if shell and shell.split()[0] not in _COMMAND_SHELLS:
            continue
        commands.extend(found)
    cleaned: list[str] = []
    for command in commands:
        command = command.replace("\t", " ")
        command = "".join(ch for ch in command if ch.isprintable()).strip()
        if not command or command.startswith("#") or command in _SHELL_KEYWORDS:
            continue
        if _is_bookkeeping(command):
            continue
        if len(command) > _CI_COMMAND_WIDTH:
            command = command[: _CI_COMMAND_WIDTH - 1] + "…"
        cleaned.append(command)
    return cleaned


def _drop_heredoc_bodies(block: list[str]) -> list[str]:
    """Drop heredoc bodies, which are data for the line above rather than commands.

    A body is dropped only when its terminator line is present, so a misread `<<`
    leaves extra lines in the list instead of hiding a command.
    """
    kept: list[str] = []
    index = 0
    while index < len(block):
        line = block[index]
        kept.append(line)
        index += 1
        terminator = _heredoc_terminator(line)
        if terminator and terminator in block[index:]:
            index = block.index(terminator, index) + 1
    return kept


def _heredoc_terminator(line: str) -> str:
    """Return the word ending a heredoc that `line` opens, or "" if it opens none."""
    quote = ""
    arithmetic = 0
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in {"'", '"'}:
            quote = char
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            return ""
        elif line.startswith("((", index):
            arithmetic += 1
            index += 2
            continue
        elif arithmetic and line.startswith("))", index):
            arithmetic -= 1
            index += 2
            continue
        elif line.startswith("<<<", index):
            index += 3
            continue
        elif not arithmetic and line.startswith("<<", index):
            match = _HEREDOC_WORD.match(line, index + 2)
            if match:
                return match["word"]
        index += 1
    return ""


def _step_shell(lines: list[str], index: int, key_column: int) -> str:
    """Return the `shell:` declared by the workflow step that owns `lines[index]`."""

    def indent(line: str) -> int:
        return len(line) - len(line.lstrip())

    def opens_step(line: str) -> bool:
        return line.lstrip().startswith("- ") and indent(line) == key_column - 2

    start = index
    while not opens_step(lines[start]):
        start -= 1
        if start < 0:
            return ""
        line = lines[start]
        if line.strip() and not line.lstrip().startswith("#") and indent(line) < key_column \
                and not opens_step(line):
            return ""
    end = index + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() and not line.lstrip().startswith("#") and indent(line) < key_column:
            break
        end += 1
    for line in lines[start:end]:
        match = _SHELL_KEY.match(line)
        if match and len(match["indent"]) == key_column:
            return match["value"].strip().strip("'\"")
    return ""


def _is_bookkeeping(command: str) -> bool:
    """Skip a line only when every command in the chain or pipeline is bookkeeping.

    `cd web && npm test` and `set -e; make lint` still carry a check. A trailing single
    `&` starts a background service rather than a check.
    """
    if command.endswith("&") and not command.endswith("&&"):
        return True
    # Inspect unquoted separators without treating literal pipes in messages as commands.
    start = index = 0
    quote = ""
    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        # A bookkeeping command can run a check in a substitution, even in double
        # quotes. Keep the line rather than trying to parse nested shell syntax.
        if quote != "'" and (
            char == "`" or (command.startswith("$(", index) and not command.startswith("$((", index))
        ):
            return False
        if quote:
            if char == quote:
                quote = ""
        elif char in {"'", '"'}:
            quote = char
        elif char == "#" and (index == start or command[index - 1].isspace()):
            break
        elif match := _COMMAND_SEPARATOR.match(command, index):
            part = command[start:index].strip()
            if part and not _bookkeeping_segment(part):
                return False
            start = index = match.end()
            continue
        index += 1
    last = command[start:index].strip()
    return not last or _bookkeeping_segment(last)


def _bookkeeping_segment(segment: str) -> bool:
    words = segment.split()
    if words[0] in _BOOKKEEPING_WORDS or _ASSIGNMENT.match(segment):
        return True
    return words[0] == "git" and len(words) > 1 and words[1] in _BOOKKEEPING_GIT


def _ci_commands_comment(commands: list[dict[str, str]]) -> str:
    lines = [
        "",
        "# Commands your existing CI workflows run, found by `kwik-e-gate init`.",
        "# The gate runs only the [[fast]] and [[full]] tables above. To check one of these",
        "# locally, copy it into a table, using [\"sh\", \"-c\", \"...\"] when it needs a shell:",
        "#",
        "#   [[full]]",
        '#   name = "tests"',
        '#   argv = ["python", "-m", "pytest", "-q"]',
        "#   timeout_seconds = 300.0",
        '#   globs = ["**/*"]',
        "#",
    ]
    for item in commands:
        # Keep every derived byte inside one comment line, even if a caller passes
        # unsanitized text: drop line breaks and other non-printable characters.
        entry = f"{item['workflow']}: {item['command']}"
        lines.append("# " + "".join(ch for ch in entry if ch.isprintable()))
    return "\n".join(lines) + "\n"


def _install_manifest_path(root: Path) -> Path:
    return git_dir(root) / "kwik-e-gate" / "install.json"


def is_adopted(root: Path) -> bool:
    """Keep existing enrollments fail-closed, including pre-split manifests."""
    markers = (
        _install_manifest_path(root),
        root / ".hermes" / "install.json",
        git_dir(root) / "hermes-gate" / "install.json",
    )
    return any(path.exists() or path.is_symlink() for path in markers)


def _has_test_extra(path: Path) -> bool:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return False
    project = raw.get("project", {}) if isinstance(raw, dict) else {}
    optional = project.get("optional-dependencies", {}) if isinstance(project, dict) else {}
    return isinstance(optional, dict) and isinstance(optional.get("test"), list)
