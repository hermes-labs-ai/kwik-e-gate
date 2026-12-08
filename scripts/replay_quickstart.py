#!/usr/bin/env python3
"""Replay the README quickstart as a newcomer would, in a scrubbed environment.

The fenced blocks under the README's quickstart headings run as written: a fresh
HOME, no inherited PATH entries beyond Python, Git and (optionally) Go, and the
package installed from PyPI by the README's own pip command. The only substitution
is the documented placeholder `/path/to/your/repository`, which points at a small
Go fixture with an `origin/main` and a feature branch.

Usage: python3 scripts/replay_quickstart.py [--readme README.md] [--out DIR] [--require-go]
Exit 0 when every documented step reports the documented result.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PLACEHOLDER = "/path/to/your/repository"
HEADINGS_DEMO = ("Install", "Run a local check")
HEADING_OWN = "Check your own repository"


def section(readme: str, heading: str) -> str:
    match = re.search(r"^#{2,4} " + re.escape(heading) + r"\s*$", readme, re.MULTILINE)
    if not match:
        raise SystemExit(f"README heading not found: {heading}")
    rest = readme[match.end():]
    following = re.search(r"^#{2,4} ", rest, re.MULTILINE)
    return rest[: following.start()] if following else rest


def blocks(text: str, language: str) -> list[str]:
    found = re.findall(r"^```" + language + r"\n(.*?)^```", text, re.MULTILINE | re.DOTALL)
    if not found:
        raise SystemExit(f"no {language} block found")
    return found


def json_documents(stdout: str) -> list[dict]:
    """Return every top-level JSON object printed at the start of a line."""
    decoder = json.JSONDecoder()
    documents = []
    end = 0
    for match in re.finditer(r"^\{", stdout, re.MULTILINE):
        if match.start() < end:
            continue
        try:
            value, end = decoder.raw_decode(stdout, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            documents.append(value)
    return documents


def scrubbed_env(root: Path, path_dirs: list[str]) -> dict[str, str]:
    home = root / "home"
    tmp = root / "tmp"
    home.mkdir()
    tmp.mkdir()
    return {
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "PATH": os.pathsep.join([*dict.fromkeys(path_dirs), "/usr/bin", "/bin"]),
        "LANG": "C.UTF-8",
        "PIP_NO_CACHE_DIR": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    }


def run_bash(script: str, cwd: Path, env: dict[str, str], log: Path) -> subprocess.CompletedProcess:
    log.with_suffix(".sh").write_text(script, encoding="utf-8")
    result = subprocess.run(
        ["bash", "-c", script], cwd=cwd, env=env, text=True, capture_output=True, timeout=900, check=False
    )
    log.write_text(
        f"$ exit {result.returncode}\n--- stdout\n{result.stdout}\n--- stderr\n{result.stderr}",
        encoding="utf-8",
    )
    return result


def git(cwd: Path, env: dict[str, str], *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
        cwd=cwd, env=env, check=True, capture_output=True,
    )


def go_fixture(root: Path, env: dict[str, str]) -> Path:
    """A repository whose CI runs `go test ./...`, with an agent-style change on a branch."""
    origin = root / "origin.git"
    repo = root / "your-repository"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], env=env, check=True)
    repo.mkdir()
    git(repo, env, "init", "-q", "-b", "main")
    (repo / "go.mod").write_text("module example.com/fixture\n\ngo 1.21\n")
    (repo / "add.go").write_text("package fixture\n\nfunc Add(a, b int) int { return a + b }\n")
    (repo / "add_test.go").write_text(
        'package fixture\n\nimport "testing"\n\n'
        "func TestAdd(t *testing.T) {\n\tif Add(2, 3) != 5 {\n\t\tt.Fatal(\"Add\")\n\t}\n}\n"
    )
    workflows = repo / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "test.yml").write_text(
        "on: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: actions/checkout@v4\n      - run: go test ./...\n"
    )
    git(repo, env, "add", "-A")
    git(repo, env, "commit", "-qm", "fixture")
    git(repo, env, "remote", "add", "origin", str(origin))
    git(repo, env, "push", "-q", "origin", "main")
    git(repo, env, "fetch", "-q", "origin")
    git(repo, env, "switch", "-q", "-c", "agent-change")
    (repo / "sub.go").write_text("package fixture\n\nfunc Sub(a, b int) int { return a - b }\n")
    git(repo, env, "add", "sub.go")
    git(repo, env, "commit", "-qm", "Add Sub")
    return repo


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--readme", default=str(Path(__file__).resolve().parents[1] / "README.md"))
    parser.add_argument("--out", help="directory for transcripts and the summary")
    parser.add_argument("--require-go", action="store_true", help="fail instead of skipping step 2")
    args = parser.parse_args()

    readme = Path(args.readme).read_text(encoding="utf-8")
    demo_script = "set -eu\n" + "\n".join(
        block for heading in HEADINGS_DEMO for block in blocks(section(readme, heading), "bash")
    )
    own = section(readme, HEADING_OWN)
    own_bash = blocks(own, "bash")
    own_toml = blocks(own, "toml")
    if len(own_bash) != 2 or len(own_toml) != 1 or PLACEHOLDER not in own_bash[0]:
        raise SystemExit("unexpected shape for the 'Check your own repository' section")
    install_pin = re.search(r"pip install (kwik-e-gate==\S+)", demo_script)
    if not install_pin:
        raise SystemExit("the Install block no longer pins kwik-e-gate")

    root = Path(tempfile.mkdtemp(prefix="kwik-quickstart-"))
    out = Path(args.out).resolve() if args.out else root / "out"
    out.mkdir(parents=True, exist_ok=True)
    tools = {name: shutil.which(name) for name in ("python3", "git", "go")}
    if not tools["python3"] or not tools["git"]:
        raise SystemExit("python3 and git are required")
    path_dirs = [str(Path(tools[name]).parent) for name in ("python3", "git", "go") if tools[name]]
    env = scrubbed_env(root, path_dirs)
    if shutil.which("kwik-e-gate", path=env["PATH"]):
        raise SystemExit("a kwik-e-gate executable is already on the scrubbed PATH")
    work = root / "work"
    work.mkdir()
    summary: dict = {"install": install_pin.group(1), "tools": tools, "steps": {}}
    failures: list[str] = []

    def expect(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)

    # Step 1: Install + Run a local check, exactly as written.
    demo = run_bash(demo_script, work, env, out / "1-demo.log")
    docs = json_documents(demo.stdout)
    statuses = [(doc.get("command"), doc.get("status")) for doc in docs]
    summary["steps"]["demo"] = {"exit": demo.returncode, "results": statuses}
    expect(demo.returncode == 0, f"demo exited {demo.returncode}")
    expect(statuses == [("init", "PASS"), ("run", "PASS"), ("verify", "PASS")],
           f"demo results {statuses}")
    version = install_pin.group(1).split("==", 1)[1]
    expect(f"kwik-e-gate {version}" in demo.stdout, "installed version differs from the pin")

    # Step 2: Check your own repository, on a Go fixture with origin/main.
    if not tools["go"]:
        summary["steps"]["own-repository"] = "SKIPPED: go is not installed"
        expect(not args.require_go, "go is required for step 2")
    else:
        repo = go_fixture(root, env)
        activate = f". {shlex.quote(str(work / '.venv' / 'bin' / 'activate'))}\nset -eu\n"
        first = own_bash[0].replace(PLACEHOLDER, shlex.quote(str(repo)))
        append = f"cat >> .hermes/gate.toml <<'TOML'\n\n{own_toml[0]}TOML\n"
        # The README says the generated workflow is optional for a local pilot.
        prune = "rm .github/workflows/hermes-quality.yml\n"
        own_run = run_bash(
            activate + first + "\n" + prune + append + own_bash[1], work, env, out / "2-own.log"
        )
        docs = json_documents(own_run.stdout)
        results = [(doc.get("command"), doc.get("status")) for doc in docs]
        run_doc = next((doc for doc in docs if doc.get("command") == "run"), {})
        checks = [(c.get("name"), c.get("status")) for c in run_doc.get("receipt", {}).get("checks", [])]
        init_doc = next((doc for doc in docs if doc.get("command") == "init"), {})
        summary["steps"]["own-repository"] = {
            "exit": own_run.returncode,
            "results": results,
            "run_checks": checks,
            "init_declared": init_doc.get("declared_checks"),
            "init_warnings": init_doc.get("warnings"),
        }
        expect(own_run.returncode == 0, f"own-repository steps exited {own_run.returncode}")
        # `plan` prints a PLANNED result without a "command" field.
        expect([status for _, status in results] == ["PASS", "PLANNED", "PASS", "PASS"]
               and [command for command, _ in results if command] == ["init", "run", "verify"],
               f"own-repository results {results}")
        expect(("go-test", "PASS") in checks, f"go-test did not pass: {checks}")

        # Negative control: a broken test must FAIL and name the declared check.
        (repo / "add.go").write_text("package fixture\n\nfunc Add(a, b int) int { return a - b }\n")
        broken = run_bash(
            activate + f"cd {shlex.quote(str(repo))}\n" + own_bash[1], work, env, out / "3-broken.log"
        )
        docs = json_documents(broken.stdout)
        run_doc = next((doc for doc in docs if doc.get("command") == "run"), {})
        failed = [c.get("name") for c in run_doc.get("receipt", {}).get("checks", []) if c.get("status") == "FAIL"]
        summary["steps"]["negative-control"] = {
            "exit": broken.returncode, "run_status": run_doc.get("status"), "failed_checks": failed,
        }
        expect(broken.returncode != 0 and run_doc.get("status") == "FAIL" and "go-test" in failed,
               f"broken change was not reported as a go-test FAIL: {failed}")

    summary["failures"] = failures
    summary["status"] = "PASS" if not failures else "FAIL"
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
