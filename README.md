<h1 align="center">Kwik-E-Gate</h1>

> **Experimental / work in progress:** Kwik-E-Gate is under active development. Interfaces and behavior may change; evaluate it on your own repositories before relying on it.

<p align="center">
  <img src="docs/assets/kwik-e-gate-header.jpg" alt="Kwik-E-Gate — don't forget the receipt">
</p>

<p align="center"><strong>Run the checks. Get PASS or FAIL. Keep the receipt.</strong></p>

<p align="center">
  <a href="#quickstart">Quickstart</a> · <a href="#how-it-works">How it works</a> · <a href="#real-example">Real example</a> · <a href="#github-action">GitHub Action</a>
</p>

Use Kwik-E-Gate to choose fast or full checks from the changed files and run
the commands **your repository declares**. It produces a PASS/FAIL receipt you
can verify later. Local checks require Git and Python. Use
[Hermes Gate](https://github.com/roli-lpci/hermes-gate) for a repository
that uses its explicit completion and Git boundary checks. The two Python
packages can share an environment. Choose one tool to manage a repository's
`.hermes/gate.toml`. [Migration and release](docs/MIGRATION.md)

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

In your own repository, review `.hermes/gate.toml`, install the tools your
checks use, and use `kwik-e-gate plan` to preview the selected checks. To keep
a receipt outside the checkout, use `run --output <path>` and
`verify --receipt <path>`.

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
