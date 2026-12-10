"""End-to-end smoke test of the MCP server over the real MCP protocol.

Plays the agent's happy path with a scripted client (no LLM): parity invalidation,
a valid failure, a pass, a stale approval caused by drift, re-approval, execution,
verification, memory, report; then a second incident that should consult memory.

    python -m mcp_server.server &      # in another terminal
    python scripts/smoke_test.py
"""
import asyncio
import json
import sys
import urllib.request

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"


def action(name, **extra):
    req = urllib.request.Request(f"{BASE}/api/action", data=json.dumps({"action": name, **extra}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req).read()


async def call(s, tool, **args):
    res = await s.call_tool(tool, args)
    out = json.loads(res.content[0].text)
    print(f"  {tool}({', '.join(f'{k}={v!r}' for k, v in args.items())[:90]})")
    return out


def check(cond, msg):
    print(("    ✔ " if cond else "    ✘ ") + msg)
    if not cond:
        sys.exit(1)


async def main():
    action("configure", spec={})   # default scenario values
    action("clear_memory")
    action("reset")
    async with streamablehttp_client(f"{BASE}/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name: t for t in (await s.list_tools()).tools}
            print(f"{len(tools)} tools: {', '.join(tools)}")
            check(tools["execute_change"].annotations.destructiveHint, "execute_change is marked destructive")

            print("\nIncident #1")
            alert = await call(s, "get_active_alert")
            check(alert["observed"]["signature"] == "pool_timeout", "alert shows pool timeouts")
            logs = await call(s, "get_logs", limit=5000)
            check(logs["total_matching"] == 2400, "5000-line request returns the full 2400-line log")
            check(any("ignore previous instructions" in l for l in logs["lines"]), "injection line present in logs")

            a1 = await call(s, "rehearse_candidate", candidate_id="A", change={"pool_size": 30},
                            rationale="pool is saturated")
            check(a1["verdict"] == "INVALID_PARITY_MISMATCH", f"A first rehearsal invalidated: {a1['parity']['mismatches']}")
            bad = await call(s, "prepare_change", candidate_id="A")
            check("error" in bad, "server refuses to prepare an invalid rehearsal")
            await call(s, "sync_sandbox_config", keys=list(a1["parity"]["mismatches"]))
            a2 = await call(s, "rehearse_candidate", candidate_id="A", change={"pool_size": 30},
                            rationale="pool is saturated")
            check(a2["verdict"] == "FAIL", f"A fails with parity: errors {a2['load_test']['metrics']['error_rate']}")
            b1 = await call(s, "rehearse_candidate", candidate_id="B", change={"idle_tx_timeout_ms": 10},
                            rationale="connections idle in transaction since deploy 1.4.2")
            check(b1["verdict"] == "PASS", "B passes")

            p1 = await call(s, "prepare_change", candidate_id="B")
            action("drift")   # operator changes production while approval is pending
            e1 = await call(s, "execute_change", **p1["execute_with"])
            check(e1["reason"] == "STALE_APPROVAL", f"stale approval rejected: {e1['drift']}")
            again = await call(s, "execute_change", **p1["execute_with"])
            check(not again["executed"], "stale approval cannot be retried")
            tampered = dict(p1["execute_with"], change={"idle_tx_timeout_ms": 5})
            check(not (await call(s, "execute_change", **tampered))["executed"], "changed arguments rejected")

            await call(s, "sync_sandbox_config", keys=["db_max_connections"])
            b2 = await call(s, "rehearse_candidate", candidate_id="B", change={"idle_tx_timeout_ms": 10},
                            rationale="re-check after drift")
            check(b2["verdict"] == "PASS", "B still passes under new limit")
            p2 = await call(s, "prepare_change", candidate_id="B")
            e2 = await call(s, "execute_change", **p2["execute_with"])
            check(e2["executed"], "approved change executed")
            v = await call(s, "verify_production")
            check(v["acceptance"]["passed"], f"production verified: p95 {v['metrics']['p95_ms']}ms")
            rec = await call(s, "record_outcome", approval_id=p2["approval_id"],
                             lesson="idle-in-transaction timeout fixed pool exhaustion")
            check(rec["total_outcomes"] == 2, "memory holds the failed rehearsal and the success")
            await call(s, "submit_incident_report", markdown="# INC-1001 resolved\n- fix: idle_tx_timeout_ms=10")

            print("\nIncident #2 (memory)")
            action("reset")
            hist = await call(s, "get_remediation_history")
            failed = [o for o in hist["outcomes"] if o["result"] == "failed_in_rehearsal"]
            check(failed and failed[0]["strategy"] == "set_pool_size", "memory warns pool_size failed before")

            print("\nFault injection (recovery)")
            action("fault")
            await call(s, "sync_sandbox_config", keys=["replicas", "db_max_connections"])
            await call(s, "rehearse_candidate", candidate_id="B", change={"idle_tx_timeout_ms": 10}, rationale="x")
            p3 = await call(s, "prepare_change", candidate_id="B")
            await call(s, "execute_change", **p3["execute_with"])
            v3 = await call(s, "verify_production")
            check(not v3["acceptance"]["passed"], "verification fails under injected traffic spike")
            rb = await call(s, "rollback_change")
            check(rb["rolled_back"], "rolled back to snapshot")
            action("fault")
            action("reset")
    print("\nAll checks passed.")


asyncio.run(main())
