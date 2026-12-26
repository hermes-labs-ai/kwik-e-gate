"""Bounded completion evidence for the moment an agent stops.

Presentation only. It reads a gate result and its receipt and renders one
short line: which checks ran, which passed, on which bytes, and where the
receipt lives. It never includes argv, stdout/stderr or profile bytes, and it
adds no authority: a PASS covers the declared checks on the bound inputs, not
correctness.
"""

from __future__ import annotations

import re
from typing import Any

MAX_NAMED_CHECKS = 6
MAX_NAME = 40
# A launch error can quote argv[0]. Only render known diagnostic labels.
_SAFE_REASONS = frozenset({
    "timeout",
    "executable unavailable",
    "check failed",
    "LintLang failed",
    "fast budget exhausted",
    "fast budget exhausted before LintLang",
    "check inputs or contract changed during execution",
    "argv must be a non-empty string array",
})
MAX_PATH = 240
MAX_MESSAGE = 600
DIGEST_PREFIX = 12
RENDERED_STATUSES = frozenset({"PASS", "FAIL", "ERROR"})

# Keep receipt text on one line without terminal or bidirectional controls.
_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]+")


def completion_evidence(
    outcome: dict[str, Any],
    *,
    receipt_path: str | None = None,
    engine: str | None = None,
    label: str = "Hermes Gate",
) -> str | None:
    """Render a PASS, FAIL or ERROR gate result as one bounded evidence line.

    Returns None without a receipt, when no check ran, or for other statuses,
    so callers keep their existing status message for those cases.
    """
    status = _token(outcome.get("status"), "")
    receipt = outcome.get("receipt")
    if status not in RENDERED_STATUSES or not isinstance(receipt, dict):
        return None
    checks = receipt.get("checks")
    if not isinstance(checks, list):
        return None
    ran = [c for c in checks if isinstance(c, dict) and _check_status(c) != "NOT_APPLICABLE"]
    if not ran:
        return None
    kind = _token(receipt.get("kind"), "fast")
    passed = [check for check in ran if _check_status(check) == "PASS"]
    failed = [check for check in ran if _check_status(check) != "PASS"]

    if status == "PASS" and not failed:
        headline = f"{len(passed)} of {len(ran)} {kind} checks passed"
    elif failed:
        headline = f"{len(failed)} of {len(ran)} {kind} checks run failed"
    else:
        headline = f"{len(passed)} {kind} checks passed, but the gate result is {status}"
    paths = receipt.get("checked_paths")
    if isinstance(paths, list):
        headline += f" · inputs: {len(paths)} changed {'file' if len(paths) == 1 else 'files'}"

    label = _text(label, MAX_NAME) or "Hermes Gate"
    producer = _text(engine, 48)
    parts = [f"{label} {status} ({producer}): {headline}" if producer else f"{label} {status}: {headline}"]
    digest = receipt.get("diff_sha256")
    if isinstance(digest, str) and digest:
        parts.append(f"bytes sha256:{_text(digest, DIGEST_PREFIX)}")
    if status != "PASS":
        reason = _reason(outcome.get("reason") or receipt.get("reason"))
        if reason:
            parts.append(f"reason: {reason}")
    if failed:
        parts.append("failed: " + _names(failed, with_reason=True))
    if passed:
        parts.append(("passed: " if status != "PASS" else "checks: ") + _names(
            passed, with_timing=status == "PASS"
        ))
    if failed and kind == "fast":
        parts.append("fast stops at the first failing check")
    location = _tail(receipt_path, MAX_PATH) or "unavailable"
    tail = f" · receipt {location} ({_freshness(outcome, receipt)})"
    if status != "PASS":
        tail += f" · Run kwik-e-gate {kind} after addressing it."
    body = " · ".join(parts)
    room = MAX_MESSAGE - len(tail)
    if len(body) > room:
        body = body[: room - 1] + "…"
    return body + tail


def _freshness(outcome: dict[str, Any], receipt: dict[str, Any]) -> str:
    if outcome.get("cached"):
        created = receipt.get("created_at")
        stamp = _text(created, 19) if isinstance(created, str) else ""
        return f"reused: same bytes as {stamp} UTC" if stamp else "reused: same bytes"
    return "fresh"


def _names(checks: list[dict[str, Any]], *, with_reason: bool = False, with_timing: bool = False) -> str:
    rendered = []
    for check in checks[:MAX_NAMED_CHECKS]:
        name = _text(check.get("name"), MAX_NAME) or "unnamed check"
        elapsed = check.get("elapsed_ms")
        if with_reason:
            reason = _reason(check.get("reason"), _exit_text(check))
            rendered.append(f"{name} ({reason})" if reason else name)
        elif with_timing and isinstance(elapsed, int) and not isinstance(elapsed, bool):
            rendered.append(f"{name} {elapsed}ms")
        else:
            rendered.append(name)
    omitted = len(checks) - MAX_NAMED_CHECKS
    if omitted > 0:
        rendered.append(f"+{omitted} more")
    return ", ".join(rendered)


def _reason(value: Any, fallback: str = "") -> str:
    if not isinstance(value, str) or not value:
        return fallback
    if value in _SAFE_REASONS or re.fullmatch(r"exit -?[0-9]{1,10}", value):
        return value
    return fallback or "see receipt"


def _exit_text(check: dict[str, Any]) -> str:
    if check.get("timed_out") is True:
        return "timeout"
    code = check.get("returncode")
    return f"exit {code}" if isinstance(code, int) and not isinstance(code, bool) else ""


def _check_status(check: dict[str, Any]) -> str:
    return _token(check.get("status"), "ERROR").upper()


def _token(value: Any, fallback: str) -> str:
    text = _text(value, 32)
    return text if text and re.fullmatch(r"[A-Za-z_]+", text) else fallback


def _tail(value: Any, limit: int) -> str:
    """Keep the meaningful end of a long path instead of cutting it mid-way."""
    text = _text(value, 4096)
    return text if len(text) <= limit else "…" + text[-(limit - 1):]


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return _UNSAFE.sub(" ", value).strip()[:limit]
