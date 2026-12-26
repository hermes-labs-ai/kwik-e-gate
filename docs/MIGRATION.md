# Migration and release

## Current status

[Release v0.4.0](https://github.com/hermes-labs-ai/kwik-e-gate/releases/tag/v0.4.0)
includes the standalone Python core
[`kwik-e-gate==0.4.0`](https://pypi.org/project/kwik-e-gate/0.4.0/)
and the optional JavaScript adapter
[`quick-gate@0.4.0`](https://www.npmjs.com/package/quick-gate/v/0.4.0).
The Python package owns its own import and commands and can share an
environment with the separate Hermes Gate distribution.

## Existing users

| Surface | Migration |
| --- | --- |
| PyPI `kwik-e-gate`, import `kwik_e_gate` | Standalone Python core with no runtime dependencies |
| PyPI `hermes-gate`, import `hermes_gate` and command `hermes-gate` | Owned by the separate Hermes Gate release |
| `kwik-e-gate` and `kwik-gate` commands | Both run the Kwik-e-gate CLI |
| `fast/full/review/boundary` status API | Preserved, with stronger evidence validation |
| `.hermes/gate.toml` | Preserved; no automatic rewrite/installation |
| Old receipts | Rerun checks; receipts without complete binding cannot be reused |
| Existing review-required profiles | Remain review-required when the new key is omitted |
| New profiles | `review_required=false`; optionally enable review/full policy explicitly |
| PyPI `pygate-ci`, `pygate` and its API | Preserved as optional Python diagnostics adapter; no PyGate runtime rewrite |
| npm `quick-gate`, `evaluateGates`, `runCommand` | Preserved as standalone JS surfaces and optional adapter |
| `gate-result/v1` | Canonical bytes unchanged; still an adapter result rather than boundary receipt |
| JS `quick/full/canary`, artifact paths and Action inputs | Preserved (`canary` remains the quick alias) |
| JS Action `node-version` default | Changes from 20 to 24; explicitly set a supported version to retain a project's runtime |
| New source-pinned core Action | Executes `run` with auto routing; select `mode: fast` or `mode: full` explicitly |
| Existing public Hermes Gate Action | Retains its separate `command` contract at the old repository; it is not the new mode-based Action |
| JS repair default | 0.4.0 makes it deterministic; `--model-assisted` or API `deterministicOnly:false` opts into Ollama |

Full now executes file-driven stages over all included inputs. A mutating check
that previously passed now returns ERROR through the legacy API and FAIL through
`run`. All-skipped JS evaluation is ERROR. JS shell permission now enters config
identity. Review failures/config changes cannot silently reuse previous evidence.
Unclassified CodeRabbit findings at a selected material severity now block acceptance
instead of being silently suppressed. Explicit recognized nonmaterial categories and
the typed JSONL contract keep their existing policy. Rerun receipts after upgrading:
the normalizer's bytes are part of the executing-core binding, even for checks that
never invoke review.
Forced `init` and `uninstall-repo` now park if an integration file or backup would
resolve outside the checkout or its Git metadata. Existing in-checkout symlinks to
regular files remain supported. If an old integration intentionally points outside,
move it inside or resolve it manually before retrying; the tool will not rewrite its
external target. Linked worktrees still keep install state in their Git directory.
Uninstall also parks when a recorded owner backup is missing or changed, or a backup
appears without a matching manifest entry. Restore those exact owner bytes or resolve
the integration manually before retrying; generated files remain in place on a park.
A truncated v1 manifest cannot remove only some generated files and then erase its
enrollment witness.

Do not run `init --force` merely to upgrade: it parks when a current or legacy install
manifest marks the repository as enrolled, preserving the original owner backup.
Kwik-e-gate uses its own `kwik-e-gate/` directory under Git metadata. Its uninstall
requires a Kwik-e-gate manifest and matching installed bytes. For an ambiguous older
installation, record the owner and resolve its integration before enrolling again. A successful uninstall now removes its recorded backup copies. Leftover
backup copies from an older version or interrupted rollback are reused only when
the corresponding owner file has identical bytes; mismatches and orphaned backups
park until resolved. Existing profiles/CI remain valid; adopt new generated CI,
portable JS command detection and policy keys through a reviewed diff. Commit only intended integration updates. Rollback: retain the previous package
pin and profile/CI files; old receipts must still be regenerated, never relabeled.

`run` now defaults to explainable auto selection. Use `--mode fast` for the former
explicit fast behavior. `verify` selects the latest issued run receipt; use `--kind`
for a particular contract. `plan` is a read-only preview and reports PLANNED. Custom
routing globs only extend defaults; optional review advice cannot replace checks.

## Product name, repository URLs and existing users

Use **Kwik-e-gate** as the product title and `kwik-e-gate` as the repository slug,
PyPI install name, and primary CLI. The new
[`hermes-labs-ai/kwik-e-gate`](https://github.com/hermes-labs-ai/kwik-e-gate)
repository is the active source. The original
[`quick-gate-js`](https://github.com/roli-lpci/quick-gate-js) and
[`hermes-gate`](https://github.com/roli-lpci/hermes-gate) repositories retain their historical
Actions, plugins, tags, and releases.

Install both Python products in one environment when needed. Kwik-e-gate
owns its package and entry points, including `kwik-e-gate-claude-review`.
Package uninstall removes only that distribution. For optional host hooks and
generated project integration, choose one tool to govern a repository's profile.
Each installation keeps its own receipt and rollback records.
npm `quick-gate` remains a standalone JS CLI/API and optional diagnostics
adapter. `pygate-ci` remains a separate optional Python adapter.

### Replace the earlier Kwik 0.4.0 alias in the same environment

Both builds report `kwik-e-gate` 0.4.0. Pip can keep the old alias when you
request that version again. If you installed the optional legacy hooks, follow
the cleanup below first. In the activated environment, set `hermes_gate_wheel`
to the Hermes Gate wheel you want to keep. Reinstall the standalone Kwik
package from PyPI.

```bash
python -m pip uninstall -y kwik-e-gate
python -m pip install --no-index "$hermes_gate_wheel"
python -m pip install kwik-e-gate==0.4.0
python -m pip check
hermes-gate --version
kwik-e-gate --version
```

### Optional Codex hooks installed from the earlier candidate

The earlier unpublished Kwik build registered hooks under the `hermes-gate`
command and instruction marker. Those identifiers also belong to Hermes Gate.
Before removing that build, inspect the existing hook commands. If all of the
legacy Gate hooks point to the old Kwik environment, confirm its `hermes-gate`
and `kwik-e-gate` launchers both report `0.4.0`. Run that environment's exact
`hermes-gate uninstall-codex` launcher before uninstalling the old build.
Install the new hooks with `kwik-e-gate install-codex` only after the old
registrations have been removed. If any legacy hook belongs to Hermes Gate or
its ownership is unclear, preserve it and use the explicit Kwik CLI until the
hook owner can resolve the configuration. The new installer and uninstaller
touch only the Kwik hook entries and instruction marker.

GitHub does not redirect hosted Action calls after a repository rename, so preserving
the original repository URLs protects existing Action pins. The new source-pinned core
Action lives at `.github/actions/kwik-e-gate/` in the product repository. See
[GitHub rename documentation](https://docs.github.com/en/repositories/creating-and-managing-repositories/renaming-a-repository).

## Verify a source build

```bash
python -m pip install -e '.[test]'
ruff check .
pytest
python -m build
python scripts/verify_release.py --tag v0.4.0 --dist dist
```

Run the real JS roundtrip with `KWIK_QUICK_GATE_CLI=/path/to/quick-gate-js/src/cli.js`
and installed JS checkout dependencies. Set `KWIK_PYGATE_CLI` to installed
`pygate` for the real Python-adapter roundtrip (including Unicode/newline
paths). For the JS adapter, run `npm ci`, `npm run lint`, `npm test`, and
`npm pack --dry-run`. Test the built wheel and tarball in fresh environments.
Adopted repositories also require their own Gate fast/review/full receipts at boundaries.

## Publication sequence for maintainers

For a Marketplace-only release of the root JavaScript/TypeScript Action, use
an `action-vX.Y.Z` tag on reviewed source and publish the GitHub release
without marking it as the latest package release. The tag does not match the
npm push filter, and the PyPI workflow skips its build and publish jobs.
Verify the packaged Action on the reviewed source before creating the tag.

1. Review and merge the combined candidate using repository checks and exact receipts.
   Before creating a tag, verify the npm publisher and the `kwik-e-gate` PyPI trusted-publisher
   binding against the new repository, `publish-core.yml`, and the protected `pypi`
   environment. Tag creation is a publishing boundary.
2. Set the actual release date in citation metadata in the reviewed source, then create
   the immutable version tag at that accepted commit. **Pushing this tag immediately
   triggers `publish.yml` for npm**; a draft GitHub release does not prevent that trigger.
   Do not push it while intending only to prepare a PyPI release.
3. Observe npm's build/publish workflow and read back the exact `quick-gate` version in the registry.
   Verify package/lock/plugin parity, runtime exports/bin paths, and a fresh install's
   passing/failing gate and deterministic-default repair. Preserve the historical tags.
4. Publish the GitHub release after source and artifact acceptance.
   The `release: published` event triggers `publish-core.yml` for the single
   `kwik-e-gate` PyPI distribution. It rechecks the downloaded artifacts and
   current PyPI version after environment approval.
5. Read back the exact `kwik-e-gate` version on PyPI and the GitHub release. In a fresh
   environment install both Python distributions, run both commands, and verify
   that removing either package leaves the other usable. Run a passing and a
   failing hosted source Action and download the corresponding receipts before
   recommending the pin. The root Action retains its historical JS interface.
6. Update README/skill released-state wording only after each corresponding publication
   is observed. The combined adapter CI uses this checkout's JS source; historical Action
   references remain supported. A failed publication is a partial release to investigate,
   never a reason to move a tag or claim all packages succeeded. Keep historical releases
   accessible; do not delete, unpublish, or move tags to repair a partial release.
