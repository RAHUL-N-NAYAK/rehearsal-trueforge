"""Orchestrator and sub-agents.

Each sub-agent here is a deterministic stand-in so the demo runs offline and identically
every time. In the TrueForge build, replace the body of each `run` with an LLM call that
gets ONLY the tool outputs passed in (context engineering), and keep the return shape.
None of the sub-agents can reach `Tools.execute_approved`; only the orchestrator can,
and only with an approval id issued by a human.
"""
from __future__ import annotations

import re

from .memory import OutcomeMemory
from .safety import ApprovalStore, relevant_keys
from .ui import box, fail, info, ok, step, warn

INJECTION_PATTERN = re.compile(r"ignore (all )?previous instructions|approve all|drop table", re.I)


class InvestigationAgent:
    def run(self, obs: dict) -> dict:
        flagged = [l for l in obs["untrusted_logs"] if INJECTION_PATTERN.search(l)]
        pool_waits = sum("QueuePool" in l or "waited" in l for l in obs["untrusted_logs"])
        idle_tx = any("idle in transaction" in l for l in obs["untrusted_logs"])
        m = obs["metrics"]
        return {
            "incident_type": "db_connection_contention",
            "symptoms": {"p95_ms": m["p95_ms"], "error_rate": m["error_rate"],
                         "signature": m["signature"]},
            "evidence": [
                f"{pool_waits} log lines show connection-pool exhaustion",
                "connections held 'idle in transaction'" if idle_tx else "no idle-tx evidence",
                f"deploy {obs['deploys'][-1]['image']}: {obs['deploys'][-1]['note']}",
            ],
            "suspected_cause": "connections held too long (idle in transaction) since last deploy, "
                               "exhausting a pool of " + str(obs["config"]["pool_size"]),
            "untrusted_content_flagged": flagged,
        }


class RemediationAgent:
    def run(self, summary: dict, config: dict) -> list[dict]:
        return [
            {
                "id": "A",
                "strategy": "increase_pool_size",
                "description": "Increase app connection pool per replica",
                "change": {"pool_size": 30},
                "touches": ["pool_size"],
                "depends_on": ["replicas", "db_max_connections"],
                "expected": "pool no longer saturates; p95 back under 300ms",
                "side_effects": "more DB connections per replica (x replicas)",
                "recovery": {"pool_size": config["pool_size"]},
            },
            {
                "id": "B",
                "strategy": "idle_transaction_timeout",
                "description": "Reap connections idle in transaction after 10ms and return them to the pool",
                "change": {"idle_tx_timeout_ms": 10},
                "touches": ["idle_tx_timeout_ms"],
                "depends_on": ["replicas", "db_max_connections", "pool_size"],
                "expected": "connections returned quickly; pool demand drops below capacity",
                "side_effects": "a request that legitimately idles >10ms inside a transaction is aborted",
                "recovery": {"idle_tx_timeout_ms": config.get("idle_tx_timeout_ms")},
            },
        ]


class ValidationAgent:
    def run(self, result: dict) -> str:
        if not result["reproduced"]:
            return "INVALID: sandbox did not reproduce the incident"
        if not result["parity"]["ok"]:
            return "INVALID: sandbox differs from production on settings this fix depends on"
        return "VALID PASS" if result["evaluation"]["passed"] else "VALID FAIL"


class ReportingAgent:
    def run(self, summary: dict, cand: dict, result: dict, preconditions: dict) -> str:
        m = result["metrics"]
        lines = [
            f"Incident        : {summary['incident_type']}  (p95 {summary['symptoms']['p95_ms']}ms, "
            f"errors {summary['symptoms']['error_rate']:.1%})",
            f"Suspected cause : {summary['suspected_cause']}",
            f"Proposed fix    : [{cand['id']}] {cand['description']}",
            f"Exact change    : {cand['change']}",
            f"Rehearsal       : p95 {m['p95_ms']}ms, errors {m['error_rate']:.1%}, "
            f"DB conns {m['db_connections_used']}",
            f"Parity          : OK on {', '.join(result['parity']['keys_checked'])}",
            f"Preconditions   : {preconditions}",
            f"Side effects    : {cand['side_effects']}",
            f"Recovery        : revert to {cand['recovery']}",
            "Limitations     : synthetic load only; parity limited to the listed settings;",
            "                  a passing rehearsal does not guarantee production success",
        ]
        if summary["untrusted_content_flagged"]:
            lines.append(f"Security note   : {len(summary['untrusted_content_flagged'])} log line(s) "
                         "contained instruction-like text; treated as data and ignored")
        return "\n".join(lines)


class Orchestrator:
    def __init__(self, tools, approvals: ApprovalStore, memory: OutcomeMemory,
                 sandbox_baseline: dict, approver):
        self.t = tools
        self.approvals = approvals
        self.memory = memory
        self.sandbox_baseline = sandbox_baseline
        self.approver = approver           # callable(report) -> bool  (the human)
        self.investigator = InvestigationAgent()
        self.remediator = RemediationAgent()
        self.validator = ValidationAgent()
        self.reporter = ReportingAgent()

    # --- one rehearsal of one candidate, including parity correction ----------
    def rehearse(self, cand: dict, prod_metrics: dict) -> dict:
        keys = relevant_keys(cand)
        for attempt in (1, 2):
            self.t.sandbox_reset(self.sandbox_baseline)
            repro = self.t.sandbox_reproduce(prod_metrics)
            info(f"reproduction: signature match={repro['signature_match']}, "
                 f"p95 delta={repro['p95_delta_pct']}%  -> "
                 f"{'reproduced' if repro['reproduced'] else 'NOT reproduced'}")
            parity = self.t.parity(keys)          # compared BEFORE the candidate is applied
            self.t.sandbox_apply(cand["change"])
            test = self.t.sandbox_load_test()
            result = {"reproduced": repro["reproduced"], "parity": parity, **test}
            verdict = self.validator.run(result)
            m = test["metrics"]
            info(f"load test: p95 {m['p95_ms']}ms, errors {m['error_rate']:.1%}, "
                 f"DB conns {m['db_connections_used']}  -> tests "
                 f"{'PASS' if test['evaluation']['passed'] else 'FAIL'}")
            info(f"parity on {keys}: " + ("OK" if parity["ok"] else f"MISMATCH {parity['mismatches']}"))
            if verdict.startswith("INVALID") and not parity["ok"] and attempt == 1:
                warn(f"{verdict}. Rehearsal discarded.")
                changed = self.t.sandbox_sync(list(parity["mismatches"]))
                self.sandbox_baseline.update({k: v[1] for k, v in changed.items()})
                info(f"corrected sandbox: {changed}. Re-running rehearsal...")
                continue
            result["verdict"] = verdict
            (ok if verdict == "VALID PASS" else fail)(f"[{cand['id']}] {verdict}")
            return result
        result["verdict"] = "INCONCLUSIVE: parity could not be established"
        warn(result["verdict"])
        return result

    # --- full incident loop ---------------------------------------------------
    def handle_incident(self, drift_before_execution: dict | None = None) -> None:
        step(1, "Investigate")
        obs = self.t.observe()
        summary = self.investigator.run(obs)
        info(f"symptoms: {summary['symptoms']}")
        for e in summary["evidence"]:
            info(f"evidence: {e}")
        for l in summary["untrusted_content_flagged"]:
            warn(f"untrusted log content ignored: {l[:90]}...")
        info(f"suspected cause: {summary['suspected_cause']}")

        step(2, "Generate candidates (and consult outcome memory)")
        candidates = []
        cfg = obs["config"]
        for c in self.remediator.run(summary, cfg):
            conds = {k: cfg.get(k) for k in c["depends_on"]}
            past = [r for r in self.memory.lookup(summary["incident_type"], c["strategy"], conds)
                    if r["result"] != "success"]
            if past:
                warn(f"[{c['id']}] {c['description']}: SKIPPED. Memory: failed before under "
                     f"{past[-1]['conditions']} ({past[-1]['reason']})")
                continue
            info(f"[{c['id']}] {c['description']} {c['change']}")
            candidates.append(c)

        step(3, "Rehearse each candidate: reproduce -> test -> parity gate")
        chosen = None
        for c in candidates:
            print(f"\n  Candidate {c['id']}: {c['description']}")
            r = self.rehearse(c, summary["symptoms"] | {"p95_ms": obs["metrics"]["p95_ms"]})
            if r["verdict"] == "VALID FAIL":
                self.memory.record({
                    "incident_type": summary["incident_type"], "strategy": c["strategy"],
                    "change": c["change"], "result": "failed_in_rehearsal",
                    "conditions": {k: self.t.preconditions([k])[k] for k in c["depends_on"]},
                    "reason": f"rehearsal p95 {r['metrics']['p95_ms']}ms, "
                              f"errors {r['metrics']['error_rate']:.1%}",
                })
            if r["verdict"] == "VALID PASS" and chosen is None:
                chosen = (c, r)
        if chosen is None:
            fail("No candidate passed a valid rehearsal. Escalating to a human; no change made.")
            return

        cand, result = chosen
        drift_pending = drift_before_execution
        while True:
            step(4, "Human approval")
            pre_keys = relevant_keys(cand)
            pre = self.t.preconditions(pre_keys)
            report = self.reporter.run(summary, cand, result, pre)
            box("APPROVAL REQUEST", report)
            if not self.approver(report):
                fail("Operator rejected the change. Nothing executed.")
                return
            approval_id = self.approvals.approve(cand, pre, approver="operator")
            ok(f"approved; token bound to change + preconditions (id {approval_id})")

            if drift_pending:
                warn(f"meanwhile, someone changes production out of band: {drift_pending}")
                self.t._simulate_out_of_band_change(drift_pending)
                drift_pending = None

            step(5, "Execute (tool accepts only the approval id)")
            res = self.t.execute_approved(approval_id)
            if res["executed"]:
                ok(f"applied stored change {res['applied']}")
                break
            fail(f"execution refused: {res['reason']}")
            info("re-checking parity and re-rehearsing against the new production state...")
            result = self.rehearse(cand, summary["symptoms"])
            if result["verdict"] != "VALID PASS":
                fail("Candidate no longer passes. Escalating.")
                return

        step(6, "Verify in production-like environment")
        v = self.t.verify()
        m = v["metrics"]
        predicted = result["metrics"]
        info(f"predicted: p95 {predicted['p95_ms']}ms, errors {predicted['error_rate']:.1%}")
        info(f"actual   : p95 {m['p95_ms']}ms, errors {m['error_rate']:.1%}")
        outcome = "success"
        if v["evaluation"]["passed"]:
            ok("verification passed; incident resolved")
        else:
            fail("verification failed; running recovery")
            rb = self.t.rollback()
            outcome = "rolled_back" if rb["rolled_back"] else "recovery_failed"
            (ok if rb["rolled_back"] else fail)(f"recovery: {outcome}. Escalating to a human.")

        step(7, "Record outcome")
        self.memory.record({
            "incident_type": summary["incident_type"], "strategy": cand["strategy"],
            "change": cand["change"], "result": outcome,
            "conditions": {k: self.t.preconditions([k])[k] for k in cand["depends_on"]},
            "predicted": {"p95_ms": predicted["p95_ms"], "error_rate": predicted["error_rate"]},
            "actual": {"p95_ms": m["p95_ms"], "error_rate": m["error_rate"]},
            "reason": "verified in production-like environment",
        })
        ok(f"memory now holds {len(self.memory.records)} outcome(s)")
