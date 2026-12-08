"""Deterministic safety layer. Plain code, no LLM judgement anywhere in this file."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets

# Acceptance criteria for a remediation (rehearsal and post-execution verification).
P95_LIMIT_MS = 300.0
ERROR_RATE_LIMIT = 0.01

# Reproduction tolerance: same error signature, p95 within +/-20% of production.
REPRO_P95_TOLERANCE = 0.20

# Settings always compared, regardless of candidate (they shape the incident itself).
BASELINE_PARITY_KEYS = ["image", "pool_size"]

# Every setting the parity checker knows how to compare and sync.
PARITY_KEYS = ["image", "replicas", "pool_size", "db_max_connections", "idle_tx_timeout_ms"]

# Which settings a change to each key depends on. Parity scope is derived from this
# table in code, so the LLM cannot narrow it.
DEPENDENCIES = {
    "pool_size": ["replicas", "db_max_connections"],
    "idle_tx_timeout_ms": ["replicas", "db_max_connections", "pool_size"],
}

# The only changes the agent may propose, with allowed ranges.
ALLOWED_CHANGES = {
    "pool_size": (1, 200),
    "idle_tx_timeout_ms": (1, 60_000),
}


def validate_change(change: dict) -> str | None:
    if not change:
        return "change is empty"
    for key, value in change.items():
        if key not in ALLOWED_CHANGES:
            return f"'{key}' cannot be changed by this agent; allowed: {sorted(ALLOWED_CHANGES)}"
        lo, hi = ALLOWED_CHANGES[key]
        if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
            return f"'{key}' must be an integer in [{lo}, {hi}]"
    return None


def scope_for_change(change: dict) -> list[str]:
    keys = set(BASELINE_PARITY_KEYS) | set(change)
    for key in change:
        keys |= set(DEPENDENCIES.get(key, []))
    return sorted(keys)


def preconditions_hash(preconditions: dict) -> str:
    return hashlib.sha256(canonical(preconditions).encode()).hexdigest()[:16]


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def check_reproduction(prod_metrics: dict, sandbox_metrics: dict) -> dict:
    same_sig = prod_metrics["signature"] == sandbox_metrics["signature"]
    delta = abs(sandbox_metrics["p95_ms"] - prod_metrics["p95_ms"]) / prod_metrics["p95_ms"]
    ok = same_sig and delta <= REPRO_P95_TOLERANCE
    return {
        "reproduced": ok,
        "signature_match": same_sig,
        "p95_delta_pct": round(delta * 100, 1),
    }


def relevant_keys(candidate: dict) -> list[str]:
    """Parity scope = baseline keys + what the candidate touches + what those depend on."""
    keys = set(BASELINE_PARITY_KEYS) | set(candidate["touches"]) | set(candidate["depends_on"])
    return sorted(keys)


def check_parity(prod_cfg: dict, sandbox_cfg: dict, keys: list[str]) -> dict:
    mismatches = {
        k: {"production": prod_cfg.get(k), "sandbox": sandbox_cfg.get(k)}
        for k in keys
        if prod_cfg.get(k) != sandbox_cfg.get(k)
    }
    return {"keys_checked": keys, "mismatches": mismatches, "ok": not mismatches}


def evaluate(metrics: dict) -> dict:
    checks = {
        f"p95 <= {P95_LIMIT_MS:.0f}ms": metrics["p95_ms"] <= P95_LIMIT_MS,
        f"error rate <= {ERROR_RATE_LIMIT:.0%}": metrics["error_rate"] <= ERROR_RATE_LIMIT,
    }
    return {"passed": all(checks.values()), "checks": checks}


class ApprovalStore:
    """Binds a human approval to (exact change + production preconditions).

    The token is an HMAC over the canonical change and the precondition values captured
    at approval time. The executor recomputes it from *current* state, so any drift in the
    change or in the relevant production settings invalidates the approval.
    """

    def __init__(self):
        self._secret = secrets.token_bytes(32)
        self._approved: dict[str, dict] = {}

    def _sign(self, change: dict, preconditions: dict) -> str:
        msg = canonical({"change": change, "preconditions": preconditions}).encode()
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def approve(self, candidate: dict, preconditions: dict, approver: str) -> str:
        token = self._sign(candidate["change"], preconditions)
        approval_id = token[:12]
        self._approved[approval_id] = {
            "token": token,
            "candidate": json.loads(canonical(candidate)),   # frozen copy
            "preconditions": dict(preconditions),
            "approver": approver,
        }
        return approval_id

    def get(self, approval_id: str) -> dict | None:
        return self._approved.get(approval_id)

    def validate(self, approval_id: str, current_preconditions: dict) -> tuple[bool, str]:
        rec = self._approved.get(approval_id)
        if rec is None:
            return False, "unknown approval id"
        expected = self._sign(rec["candidate"]["change"], current_preconditions)
        if not hmac.compare_digest(expected, rec["token"]):
            drift = {
                k: {"approved": rec["preconditions"].get(k), "now": current_preconditions.get(k)}
                for k in set(rec["preconditions"]) | set(current_preconditions)
                if rec["preconditions"].get(k) != current_preconditions.get(k)
            }
            return False, f"STALE APPROVAL: preconditions drifted {drift}"
        return True, "token valid"

    def revoke(self, approval_id: str) -> None:
        self._approved.pop(approval_id, None)
