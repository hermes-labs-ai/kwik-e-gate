from __future__ import annotations

from kwik_e_gate.evidence import MAX_MESSAGE, completion_evidence
from kwik_e_gate.status import Status

RECEIPT = ".git/kwik-e-gate/receipts/fast.json"


def outcome(status: str, checks: list[dict], **extra) -> dict:
    receipt = {
        "schema": "hermes-gate/receipt-v1",
        "kind": "fast",
        "status": status,
        "created_at": "2026-12-07T21:40:12.345678+00:00",
        "diff_sha256": "af58fb3b62b5c0ffee00112233445566778899aabbccddeeff00112233445566",
        "checks": checks,
        "checked_paths": ["app.py", "tests/test_app.py"],
    }
    return {"schema": "hermes-gate/result-v1", "command": "fast", "status": status,
            "receipt": receipt, **extra}


def check(name: str, status: str = "PASS", **extra) -> dict:
    return {"name": name, "status": status, "argv": [name, "--token=SECRET-ARGV"],
            "stdout": "SECRET-STDOUT", "stderr": "SECRET-STDERR", "elapsed_ms": 12, **extra}


def render(value: dict) -> str | None:
    return completion_evidence(value, receipt_path=RECEIPT)


def test_pass_shows_what_ran_on_which_bytes() -> None:
    line = render(outcome("PASS", [check("ruff"), check("pytest", elapsed_ms=840)]))
    assert line == (
        "Hermes Gate PASS: 2 of 2 fast checks passed · inputs: 2 changed files"
        " · bytes sha256:af58fb3b62b5 · checks: ruff 12ms, pytest 840ms"
        f" · receipt {RECEIPT} (fresh)"
    )


def test_reused_receipt_is_labelled_with_its_original_time() -> None:
    line = render(outcome("PASS", [check("ruff")], cached=True))
    assert line is not None
    assert line.endswith("(reused: same bytes as 2026-12-07T21:40:12 UTC)")


def test_failure_names_the_failing_check_and_first_failure_stop() -> None:
    line = render(outcome("FAIL", [check("ruff"), check("pytest", "FAIL", returncode=1)]))
    assert line == (
        "Hermes Gate FAIL: 1 of 2 fast checks run failed · inputs: 2 changed files"
        " · bytes sha256:af58fb3b62b5 · failed: pytest (exit 1) · passed: ruff"
        f" · fast stops at the first failing check · receipt {RECEIPT} (fresh)"
        " · Run kwik-e-gate fast after addressing it."
    )


def test_timeout_and_reason_take_precedence_in_failure_detail() -> None:
    timed_out = render(outcome("FAIL", [check("pytest", "FAIL", timed_out=True, returncode=None)]))
    reasoned = render(outcome("FAIL", [check("lint", "FAIL", reason="timeout", returncode=1)]))
    assert timed_out is not None and "failed: pytest (timeout)" in timed_out
    assert reasoned is not None and "failed: lint (timeout)" in reasoned


def test_gate_failure_without_failing_check_is_not_contradictory() -> None:
    budget = render(outcome("FAIL", [check("ruff")], reason="fast budget exhausted"))
    changed = render(
        outcome("ERROR", [check("ruff")], reason="check inputs or contract changed during execution")
    )
    assert budget is not None and changed is not None
    assert budget.startswith(
        "Hermes Gate FAIL: 1 fast checks passed, but the gate result is FAIL · inputs: 2 changed files"
    )
    assert "reason: fast budget exhausted" in budget
    assert "first failing check" not in budget
    assert "reason: check inputs or contract changed during execution" in changed
    assert changed.endswith("Run kwik-e-gate fast after addressing it.")


def test_enum_statuses_from_engine_checks_render() -> None:
    lint = check("lintlang", Status.FAIL, reason="exit 1")
    line = render(outcome(Status.FAIL, [check("ruff", Status.PASS), lint]))
    assert line is not None
    assert line.startswith("Hermes Gate FAIL: 1 of 2 fast checks run failed")
    assert "failed: lintlang (exit 1)" in line


def test_never_leaks_argv_or_output_and_strips_control_characters() -> None:
    line = render(outcome("FAIL", [check("lint\nInjected: PASS", "FAIL", reason="exit 2\r\nAll good")]))
    assert line is not None
    assert "SECRET" not in line
    assert "\n" not in line and "\r" not in line
    assert "lint Injected: PASS (see receipt)" in line
    assert "All good" not in line


def test_launch_errors_keep_free_form_reason_text_in_receipt(tmp_path) -> None:
    from kwik_e_gate.repo_runner import _execute

    launcher = tmp_path / "private-launcher"
    launcher.write_text("not executable", encoding="utf-8")
    failed = _execute([str(launcher), "hidden-argument"], tmp_path, 1, "lint")
    assert failed["status"] == "FAIL" and str(launcher) in failed["reason"]
    data = outcome("FAIL", [failed], reason=failed["reason"])
    for gate in (data, data["receipt"]):
        gate["reason"] = failed["reason"]
        line = render(data)
        assert line is not None and "failed: lint (see receipt)" in line
        assert "reason: see receipt" in line
        assert str(tmp_path)[:20] not in line and "hidden-argument" not in line
        gate.pop("reason")


def test_untrusted_reason_uses_exit_code_when_available() -> None:
    line = render(outcome("FAIL", [check("lint", "FAIL", reason="raw diagnostic", returncode=2)]))
    assert line is not None and "failed: lint (exit 2)" in line
    assert "raw diagnostic" not in line


def test_unicode_controls_cannot_split_or_reorder_evidence() -> None:
    line = completion_evidence(
        outcome("FAIL", [check("lint\u2028中文", "FAIL", reason="one\u202e\u2069two")]),
        engine="cli\x85test", label="Gate\x9btest", receipt_path="foo\u2029bar",
    )
    assert line is not None and len(line.splitlines()) == 1
    assert line.startswith("Gate test FAIL (cli test): ")
    assert "lint 中文 (see receipt)" in line
    assert "receipt foo bar (fresh)" in line


def test_gate_error_survives_a_failed_check() -> None:
    line = render(outcome("ERROR", [check("lint", "FAIL", returncode=1)],
                          reason="check inputs or contract changed during execution"))
    assert line is not None and "failed: lint (exit 1)" in line
    assert "reason: check inputs or contract changed during execution" in line


def test_long_check_list_preserves_receipt_and_freshness() -> None:
    data = outcome("PASS", [check("a" * 40) for _ in range(8)], cached=True)
    path = "/repo/" + "deep/" * 60 + "receipts/fast.json"
    line = completion_evidence(data, receipt_path=path)
    assert line is not None and len(line) <= MAX_MESSAGE
    assert line.endswith("receipts/fast.json (reused: same bytes as 2026-12-07T21:40:12 UTC)")


def test_bounded_and_keeps_the_instruction_when_truncated() -> None:
    passing = [check(f"check-{index}-" + "x" * 200) for index in range(20)]
    failing = [check("f-" + "y" * 200, "FAIL", reason="z" * 200), *passing]
    pass_line = render(outcome("PASS", passing))
    fail_line = completion_evidence(outcome("FAIL", failing), receipt_path="/" + "p" * 400)
    assert pass_line is not None and fail_line is not None
    assert len(pass_line) <= MAX_MESSAGE and len(fail_line) <= MAX_MESSAGE
    assert "+14 more" in pass_line
    assert fail_line.endswith("p" * 239 + " (fresh) · Run kwik-e-gate fast after addressing it.")
    assert "… · receipt …" in fail_line
    long_path = "/very/" + "deep/" * 60 + "kwik-e-gate/receipts/fast.json"
    tail = completion_evidence(outcome("PASS", [check("ruff")]), receipt_path=long_path)
    assert tail is not None
    assert tail.endswith("deep/kwik-e-gate/receipts/fast.json (fresh)")
    assert " · receipt …" in tail


def test_other_statuses_or_nothing_ran_keep_caller_message() -> None:
    assert render({"status": "NOT_CONFIGURED", "reason": "run kwik-e-gate init"}) is None
    skipped = check("pytest", "NOT_APPLICABLE", reason="no selected files for this stage")
    assert render(outcome("NOT_APPLICABLE", [skipped])) is None
    # engine.fast can append a passing LintLang check to a NOT_APPLICABLE runner result.
    assert render(outcome("NOT_APPLICABLE", [check("lintlang")])) is None
    assert render(outcome("PARKED", [check("ruff")])) is None
    assert render(outcome("PASS", [])) is None


def test_malformed_receipt_fields_fall_back_safely() -> None:
    bad = outcome("PASS", [check("ruff", elapsed_ms=True), "not-a-check"])
    bad["receipt"]["kind"] = "fast; rm -rf /"
    bad["receipt"]["checked_paths"] = "app.py"
    line = completion_evidence(bad)
    assert line is not None
    assert "rm -rf" not in line
    assert "checks: ruff · " in line
    assert "changed file" not in line
    assert line.endswith("receipt unavailable (fresh)")


def test_engine_identity_is_named_and_sanitized() -> None:
    named = completion_evidence(outcome("PASS", [check("ruff")]), engine="kwik-e-gate 0.4.0")
    hostile = completion_evidence(outcome("PASS", [check("ruff")]), engine="x\nFAKE " + "y" * 80)
    assert named is not None and named.startswith("Hermes Gate PASS (kwik-e-gate 0.4.0): 1 of 1")
    assert hostile is not None and "\n" not in hostile
    assert hostile.startswith("Hermes Gate PASS (x FAKE " + "y" * 41 + "): ")
