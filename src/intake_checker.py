"""Intake completeness checker – pure, offline implementation."""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Mapping, Tuple

# ----------------------------------------------------------------------
# Constants
# ----------------------------------------------------------------------
STEPS: Tuple[str, ...] = (
    "connector_verified",
    "pool_endpoint_added",
    "registry_routing_written",
    "dispatch_task_verified",
    "dashboard_synced",
)

_ALLOWED_STATUS = {"ok", "failed", "pending"}
_SECRET_REGEXES = [
    re.compile(r"sk-(?:proj-)?[A-Za-z0-9][A-Za-z0-9_\-]{7,}", re.IGNORECASE),
    re.compile(r"bearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
]


# ----------------------------------------------------------------------
# Helper validation utilities
# ----------------------------------------------------------------------
def _is_valid_number(value: Any) -> bool:
    """Return True if value is a finite, non-negative int or float (bool excluded)."""
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    try:
        if not math.isfinite(value):
            return False
    except OverflowError:
        return False
    if value < 0:
        return False
    return True


def _validate_evidence_step(step: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError(f"Evidence for step '{step}' must be a mapping.")
    extra = set(payload.keys()) - {"status", "ts", "summary"}
    if extra:
        raise ValueError(f"Unknown evidence fields for step '{step}'.")
    # status
    status = payload.get("status")
    if not isinstance(status, str) or status not in _ALLOWED_STATUS:
        raise ValueError(f"Invalid status for step '{step}'.")
    # timestamp
    ts = payload.get("ts")
    if not _is_valid_number(ts):
        raise ValueError(f"Invalid timestamp for step '{step}'.")
    # summary (optional)
    summary = payload.get("summary", None)
    if summary is not None and not isinstance(summary, str):
        raise ValueError(f"Summary for step '{step}' must be a string if provided.")
    return {"status": status, "ts": ts, "summary": summary}


def _detect_secret_like(summary: str) -> bool:
    """Return True if summary looks like it contains a secret."""
    for regex in _SECRET_REGEXES:
        if regex.search(summary):
            return True
    return False


# ----------------------------------------------------------------------
# Public API
# ----------------------------------------------------------------------
def check_intake(
    evidence: Mapping[str, Any],
    now_ts: Any,
    max_evidence_age_seconds: Any = 604800,
    max_future_skew_seconds: Any = 300,
) -> Dict[str, Any]:
    """Validate intake evidence and produce a verdict.

    Parameters follow the specification in the README.
    """
    # ---- type checks for the scalar arguments ----
    if not _is_valid_number(now_ts):
        raise ValueError("now_ts must be a finite non-negative number.")
    if not _is_valid_number(max_evidence_age_seconds):
        raise ValueError("max_evidence_age_seconds must be a finite non-negative number.")
    if not _is_valid_number(max_future_skew_seconds):
        raise ValueError("max_future_skew_seconds must be a finite non-negative number.")

    # Keep original int/float values: Python compares int/float exactly,
    # while float() would round integers above 2**53 and hide violations.
    now = now_ts
    max_age = max_evidence_age_seconds
    max_skew = max_future_skew_seconds

    if not isinstance(evidence, Mapping):
        raise TypeError("evidence must be a dict-like mapping.")

    # ---- unknown keys check ----
    unknown_keys = set(evidence.keys()) - set(STEPS)
    if unknown_keys:
        raise ValueError("Unknown evidence keys.")

    # ---- containers for classification ----
    completed_steps: List[str] = []
    missing_steps: List[str] = []
    failed_steps: List[str] = []
    pending_steps: List[str] = []
    stale_steps: List[str] = []
    future_steps: List[str] = []
    secret_like_steps: List[str] = []
    warnings: List[str] = []
    # store timestamps for order checking
    ok_timestamps: Dict[str, float] = {}

    # ---- step-wise processing ----
    for step in STEPS:
        payload = evidence.get(step, None)
        if payload is None:
            missing_steps.append(step)
            continue

        # Validate structure and content
        validated = _validate_evidence_step(step, payload)
        status = validated["status"]
        ts = validated["ts"]
        summary = validated["summary"]

        if status == "ok":
            completed_steps.append(step)
            ok_timestamps[step] = ts

            # stale?
            if now - ts > max_age:
                stale_steps.append(step)
                warnings.append(f"Step '{step}' is stale (age exceeds the configured limit).")

            # future?
            if ts - now > max_skew:
                future_steps.append(step)
                warnings.append(f"Step '{step}' timestamp is in the future beyond allowed skew.")

        elif status == "failed":
            failed_steps.append(step)
        elif status == "pending":
            pending_steps.append(step)

        # secret-like detection applies whatever the status: a leaked
        # credential in a failed step's summary is still a leak.
        if summary and _detect_secret_like(summary):
            secret_like_steps.append(step)
            warnings.append(f"Step '{step}' contains possible secret in summary.")

    # ---- order violations ----
    # Report adjacent (in STEPS order) ok steps only: a non-decreasing
    # adjacent sequence is equivalent to all pairs being in order, and
    # adjacent reports point at the exact step that went backwards.
    order_violations: List[Dict[str, str]] = []
    ok_in_order = [s for s in STEPS if s in ok_timestamps]
    for earlier_step, later_step in zip(ok_in_order, ok_in_order[1:]):
        if ok_timestamps[later_step] < ok_timestamps[earlier_step]:
            order_violations.append({"earlier": earlier_step, "later": later_step})
            warnings.append(
                f"Step order violation: '{earlier_step}' occurs after '{later_step}'."
            )

    # ---- next step ----
    next_step = None
    for step in STEPS:
        if step in completed_steps:
            continue
        next_step = step
        break

    # ---- verdict ----
    if (
        len(completed_steps) == len(STEPS)
        and not stale_steps
        and not future_steps
        and not order_violations
        and not secret_like_steps
    ):
        verdict = "complete"
    else:
        verdict = "incomplete"

    result: Dict[str, Any] = {
        "verdict": verdict,
        "completed_steps": completed_steps,
        "missing_steps": missing_steps,
        "failed_steps": failed_steps,
        "pending_steps": pending_steps,
        "stale_steps": stale_steps,
        "future_steps": future_steps,
        "order_violations": order_violations,
        "secret_like_steps": secret_like_steps,
        "warnings": warnings,
        "next_step": next_step,
    }
    return result


def summarize_intakes(results: List[Mapping[str, Any]]) -> Dict[str, int]:
    """Aggregate multiple `check_intake` results."""
    if not isinstance(results, list):
        raise TypeError("results must be a list.")
    total = len(results)
    complete = 0
    incomplete = 0
    for idx, item in enumerate(results):
        if not isinstance(item, Mapping):
            raise ValueError(f"Item at index {idx} is not a dict.")
        required = {"verdict", "completed_steps", "missing_steps", "failed_steps",
                    "pending_steps", "stale_steps", "future_steps",
                    "order_violations", "secret_like_steps", "warnings", "next_step"}
        if not required.issubset(item.keys()):
            raise ValueError(f"Item at index {idx} is not a check_intake result.")
        verdict = item.get("verdict")
        if not isinstance(verdict, str) or verdict not in {"complete", "incomplete"}:
            raise ValueError(f"Item at index {idx} has an invalid verdict.")
        if verdict == "complete":
            complete += 1
        else:
            incomplete += 1
    return {"total": total, "complete": complete, "incomplete": incomplete}


def collect_evidence_stub() -> None:
    """Placeholder for real evidence collection.

    The real system would query connectors, registries, etc.
    """
    raise NotImplementedError("Real evidence collection is not implemented in this shell.")


# ----------------------------------------------------------------------
# Exported symbols for `from . import *`
# ----------------------------------------------------------------------
__all__ = [
    "STEPS",
    "check_intake",
    "summarize_intakes",
    "collect_evidence_stub",
]
