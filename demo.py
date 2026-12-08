"""Rehearsal prototype: end-to-end demo.

    python demo.py          # interactive: you approve each change
    python demo.py --yes    # auto-approve (for recording / CI)

Incident #1 shows reproduction, a parity-invalidated rehearsal, a failed candidate,
human approval, a stale approval being rejected, execution, verification and memory.
Incident #2 (the same failure a week later) shows memory skipping the known-bad fix.
"""
import argparse
from pathlib import Path

from rehearsal.agents import Orchestrator
from rehearsal.env import Environment
from rehearsal.memory import OutcomeMemory
from rehearsal.safety import ApprovalStore
from rehearsal.tools import Tools
from rehearsal.ui import banner

PROD_CONFIG = {
    "image": "orders-api:1.4.2",
    "replicas": 3,
    "pool_size": 15,              # 3 x 15 = 45 connections today
    "db_max_connections": 60,
    "idle_tx_timeout_ms": None,
}

# The sandbox was provisioned from a template: right image and pool, but a single replica
# and a roomier database. It still reproduces the incident, which is what makes it dangerous.
SANDBOX_CONFIG = {**PROD_CONFIG, "replicas": 1, "db_max_connections": 200}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="auto-approve")
    args = ap.parse_args()

    mem_path = Path(__file__).parent / "outcome_memory.json"
    mem_path.unlink(missing_ok=True)
    memory = OutcomeMemory(mem_path)

    def approver(report: str) -> bool:
        if args.yes:
            print("  operator: approve? [y/N] y  (auto)")
            return True
        return input("  operator: approve? [y/N] ").strip().lower() == "y"

    def run(title, drift=None):
        banner(title)
        prod = Environment("production-like", PROD_CONFIG)
        sandbox = Environment("rehearsal-sandbox", SANDBOX_CONFIG)
        approvals = ApprovalStore()
        tools = Tools(prod, sandbox, approvals)
        Orchestrator(tools, approvals, memory, dict(SANDBOX_CONFIG), approver) \
            .handle_incident(drift_before_execution=drift)

    run("INCIDENT #1: orders-api slow, 503s on checkout",
        drift={"db_max_connections": 50})
    run("INCIDENT #2: same failure, one week later")
    print(f"\nOutcome memory written to {mem_path}")


if __name__ == "__main__":
    main()
