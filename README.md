<h1 align="center">Kwik-E-Gate</h1>

> **Experimental / work in progress:** Kwik-E-Gate is under active development. Interfaces and behavior may change; evaluate it on your own repositories before relying on it.

<p align="center">
  <img src="docs/assets/kwik-e-gate-header.jpg" alt="Kwik-E-Gate — don't forget the receipt">
</p>

<p align="center"><strong>Run the checks. Get PASS or FAIL. Keep the receipt.</strong></p>

<p align="center">
  <a href="#quickstart">Quickstart</a> · <a href="#how-it-works">How it works</a> · <a href="#real-example">Real example</a> · <a href="#github-action">GitHub Action</a>
</p>

Start with **Kwik-E-Gate** to check agent-written changes before you open a
pull request. It runs the checks your repository defines, tells you what
passed on the current changes, and can run a separate code review using the
reviewer you configure.

## Which Gate should I use?

| Tool | When to use it |
| --- | --- |
| **Kwik-E-Gate** · `kwik-e-gate` on PyPI | Start here for a new repository. It chooses fast or full checks from the changed files, verifies whether a previous result still applies, and supports a separate review of the diff. |
| **[Hermes Gate](https://github.com/roli-lpci/hermes-gate)** · `hermes-gate` on PyPI | Use it for an explicit fast, review, and full workflow with evidence requirements for commits, pushes, and pull requests. If your repo already uses Hermes Gate, keep that setup and its existing Action pins. |
| **[Quick Gate JS](https://github.com/roli-lpci/quick-gate-js)** · `quick-gate` on npm | Run ESLint, TypeScript checks, your build, and Lighthouse where applicable. Use it on its own or as the JS/TS adapter for Kwik-E-Gate. |
| **[PyGate](https://github.com/roli-lpci/quick-gate-python)** · `pygate-ci` on PyPI, `pygate` command | Run Ruff and Pyright, with pytest in full mode. Use it on its own or as the Python adapter for Kwik-E-Gate. |

Choose one tool to manage a repository's `.hermes/gate.toml`. The two core
packages can share a Python environment. [Migration and release](docs/MIGRATION.md)

## Quickstart

### Install

Requires Python 3.11+ and Git. Install the
[standalone Python package](https://pypi.org/project/kwik-e-gate/0.4.0/)
in a virtual environment.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install kwik-e-gate==0.4.0
kwik-e-gate --version
```

### Run a local check

Try this in a disposable Git repository. `init` detects the Python project and
writes a profile, runner, and workflow.

```bash
demo=$(mktemp -d)
cd "$demo"
git init -q
touch requirements.txt
printf 'answer = 42\n' > app.py
kwik-e-gate init
kwik-e-gate run --mode fast
kwik-e-gate verify
```

The example runs `python-parse` and `diff-check`. The `run` and `verify`
JSON each report `"status": "PASS"`. If you edit `app.py`, the receipt becomes
stale. Run the checks again to verify the new bytes.

### Check your own repository

Use a branch of a repository whose checks already run in CI. Install the tools
those checks use, then run:

```bash
cd /path/to/your/repository
kwik-e-gate init
kwik-e-gate plan --base origin/main
```

`init` writes `.hermes/gate.toml`, a copied runner in `.hermes/`, and an
optional workflow. It declares only the checks it recognizes: a whitespace
`diff-check`, Python syntax and pytest when the repository has `pyproject.toml`
or `requirements.txt` (plus Ruff when it is installed), and `package.json`
scripts named `lint`, `typecheck`, `test`, or `build`. Open `.hermes/gate.toml`
before you trust a PASS. If it declares only `diff-check`, a PASS covers
whitespace errors and nothing else.

Add each command your CI runs as its own table, and change a generated
command that CI runs differently, for example `ruff check src tests` instead
of `ruff check .`. For a Go project:

```toml
[[full]]
name = "go-test"
argv = ["go", "test", "./..."]
timeout_seconds = 300.0
globs = ["**/*"]
```

Use `[[fast]]` for quick checks on changed files and `[[full]]` for whole-project
checks. Write a command that needs a shell as `["sh", "-c", "..."]`. Without
`--mode`, `run` picks a route from the changed paths: ordinary source edits get
the matching `[[fast]]` checks, while changes to tests, dependencies, CI, or the
gate profile get `[[full]]`. Before a pull request, run every declared check:

```bash
kwik-e-gate run --mode full --base origin/main
kwik-e-gate verify
```

The `run` JSON lists each check with its result and stores a receipt. `verify`
passes only if that run passed and no checked file has changed since. In an
existing repository:

- The runner in `.hermes/` is generated code. Exclude `.hermes/` if a linter
  scans the whole tree.
- `.github/workflows/hermes-quality.yml` runs the same profile in CI. A local
  pilot does not need it. Delete it if your CI already runs these checks.
- To keep a receipt outside the checkout, use `run --output <path>` and
  `verify --receipt <path>`.

### Review before opening a pull request

On a repository configured for review, run these from the checkout you want
to review.

```bash
kwik-e-gate fast
kwik-e-gate review
```

The first command runs the configured fast checks. The second invokes the
configured reviewer and reports material findings for the current diff. To
try the bundled Claude reviewer, use an existing signed-in Claude Code CLI
and set `provider = "jsonl"` and `argv = ["kwik-e-gate-claude-review"]` in
your profile's `[review]` table. It reviews a bounded patch. Tests and
linters continue to run through the check commands you declare.
[Review configuration](docs/CONFIGURATION.md#explicit-extensions)

### Decide whether to pilot

Try a pilot if agents or people open pull requests before running your checks,
and you want one local PASS or FAIL that names each check and goes stale when
the code changes. For a week, run `kwik-e-gate run --mode full --base origin/main`
before each agent-written pull request and compare its result with CI. Keep your CI.
Kwik-E-Gate runs the commands you declare on one machine, so it does not cover
CI's other operating systems, language versions, or services. Apart from an
optional LintLang scan of `AGENTS.md`, `CLAUDE.md`, and prompt files in fast
mode, it does not judge agent instructions such as `SKILL.md` files. If CI is
the only place your checks need to run, you don't need it.

## How it works

1. **You choose the checks.** `.hermes/gate.toml` names the project's commands and the paths they cover. Kwik-E-Gate never installs ESLint, pytest, or other project tools for you.
2. **It picks a route.** Ordinary source edits use matching fast checks. Changes to tests, dependencies, CI, gate configuration, auth, schemas, or migrations escalate to full. `kwik-e-gate plan` shows the choice and why; `--mode fast` or `--mode full` selects one explicitly.
3. **It runs and receipts.** The result records checks, selected paths, outputs, tool versions, and an input/contract binding. Changing included code or gate configuration makes an earlier receipt stale. Run again to get fresh evidence.

The routing decision is local and deterministic. It does not read the code to infer intent or call an LLM. The actual check time depends on the commands your project declares. [`review`](docs/CONFIGURATION.md) is an optional separate step, not a prerequisite for local PASS/FAIL.

[Configuration reference](docs/CONFIGURATION.md) covers profiles, file globs, adapters, exclusions, and review policy.

### When your agent says it is done

With the Claude Code plugin or `kwik-e-gate install-codex`, the Stop hook shows what
actually passed when a session changed code, without blocking the agent:

```text
Hermes Gate PASS (kwik-e-gate <version>): 2 of 2 fast checks passed · inputs: 2 changed files · bytes sha256:af58fb3b62b5 · checks: ruff 12ms, pytest 840ms · receipt .git/kwik-e-gate/receipts/fast.json (fresh)
```

A failing check is named with its exit code instead. The line covers the declared checks on those bytes, not correctness. [Details](docs/CONFIGURATION.md#completion-evidence-at-stop)

## Real example

While building Kwik-E-Gate, we caught a scanner-scope bug in its own fast gate. The profile selected LintLang for `AGENTS.md`, but the old runner also sent `app.py` and `notes/SKILL.md` to that scanner. An out-of-scope warning failed the run. The fix passed only `AGENTS.md` to LintLang; the same changed inputs and diff digest then passed. Both runs produced receipts.

| | Before | After |
| --- | --- | --- |
| LintLang received | `AGENTS.md`, `app.py`, `notes/SKILL.md` | `AGENTS.md` |
| Gate result | **FAIL** | **PASS** |
| Input diff | `af58fb3b62b5…` | Same digest |

[Read the replay and both saved receipt payloads](docs/demo/SCANNER-SCOPE-BUG.md). This was a gate-wiring bug, not a defect in `app.py`; the before/after makes that distinction visible.

## GitHub Action

### Basic pull request example

Use this in a `pull_request` job after preparing the tools named in
`.hermes/gate.toml`. The Action executes the source at the exact commit
behind [v0.4.0](https://github.com/hermes-labs-ai/kwik-e-gate/releases/tag/v0.4.0).

```yaml
- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
  with:
    fetch-depth: 0
    persist-credentials: false
- uses: hermes-labs-ai/kwik-e-gate/.github/actions/kwik-e-gate@bf301fca6bca633617d896131005b060e7c6b0c8 # v0.4.0
  id: gate
  with:
    mode: full
    base: ${{ github.event.pull_request.base.sha }}
- uses: actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a
  if: always() && steps.gate.outputs.receipt-path != ''
  with:
    name: kwik-e-gate-receipt
    path: ${{ steps.gate.outputs.receipt-path }}
```

The Action reports `status` and `receipt-path`. The upload step preserves the
receipt after passing or failing checks when the runner exported one.

| Input | Default | Set it when |
| --- | --- | --- |
| `mode` | `auto` | Select `fast` or `full` explicitly. |
| `working-directory` | `.` | The checkout containing the gate profile is elsewhere. |
| `base` | Empty | Supply the comparison commit for a pull request or a detached merge checkout. |
| `python-version` | `3.11` | Choose a different Python version, 3.11 or newer. |

`kwik-e-gate init` generates a workflow with its bundled stable Action pin. Use the example above to select
the v0.4.0 commit explicitly. The generated workflow uses the PR base or
previous push revision and falls back to the first parent on manual runs or
new branches. [CI examples](docs/CI-ADMISSION.md)

## What a receipt means

A PASS says the **declared checks** ran successfully on the bound local inputs. It is not a claim that the code is correct or that every dependency and external service was captured. Receipts are unsigned and local to the checkout; `verify` refuses missing, failed, stale, or incomplete evidence. If the code changes, run the gate again. If a repository also requires semantic review, run that separately.

Built by [Hermes Labs](https://hermes-labs.ai). [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [License](LICENSE) · [Changelog](CHANGELOG.md)
