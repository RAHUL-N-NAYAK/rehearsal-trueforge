"""Run the Rehearsal agent headlessly through the TrueForge HTTP API (Python SDK).

Streams the agent's work, pauses at every Tool Approval and asks you (or auto-approves),
and can simulate production drift while the first approval is pending.

    python scripts/run_headless.py                    # interactive approvals
    python scripts/run_headless.py --auto --drift     # unattended, with the stale-approval drill
"""
import argparse
import json
import os
import urllib.request

from trueforge_sdk import TrueForge
from trueforge_sdk.events import is_event_delta, merge_event_delta

PROMPT = "PagerDuty: orders-api p95 latency and 5xx alert is firing. Investigate and remediate."


def dash_action(base, name):
    req = urllib.request.Request(f"{base}/api/action", data=json.dumps({"action": name}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req).read()


def read(stream, events, state):
    """Consume events until the turn pauses or finishes. Returns pending approvals."""
    pending = []
    for ev in stream:
        state["last"] = ev.id
        if is_event_delta(ev):
            base = events.get(ev.id)
            if base is not None:
                merge_event_delta(base, ev)
            continue
        events[ev.id] = ev
        t = ev.type
        if t == "turn.created":
            state["turn"] = ev.turn_id
        elif t == "model.message":
            for tc in getattr(ev, "tool_calls", None) or []:
                print(f"  → {tc.tool_info.name}({tc.function.arguments[:110]})")
        elif t == "tool.result" or t.startswith("tool.") and "result" in t:
            pass
        elif t == "tool.approval_required":
            pending.append(ev)
        elif t == "turn.update" and ev.state.status == "paused":
            break
        elif t == "turn.done":
            state["done"] = ev.state.status
            break
    return pending


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trueforge", default=os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790"))
    ap.add_argument("--dashboard", default="http://127.0.0.1:8765")
    ap.add_argument("--agent", default="rehearsal")
    ap.add_argument("--auto", action="store_true", help="approve automatically")
    ap.add_argument("--drift", action="store_true", help="change production while the first approval waits")
    a = ap.parse_args()

    client = TrueForge(base_url=a.trueforge, timeout=600)
    session = client.sessions.create(agent={"name": a.agent})
    sid = session.data.id
    events, state, n_approvals = {}, {}, 0
    print(f"session {sid}\nuser: {PROMPT}")
    with client.sessions.create_turn_stream(session_id=sid, input=[{"type": "user.message", "content": PROMPT}]) as s:
        pending = read(s, events, state)

    while "done" not in state:
        decisions = []
        for p in pending:
            for ref in p.tool_calls:
                msg = events.get(ref.source_event_id)
                call = next((tc for tc in (msg.tool_calls or []) if tc.id == ref.id), None) if msg else None
                name = call.tool_info.name if call else "?"
                args = call.function.arguments if call else "?"
                n_approvals += 1
                print(f"\n⏸  APPROVAL REQUIRED: {name}\n   {args}")
                if a.drift and n_approvals == 1:
                    dash_action(a.dashboard, "drift")
                    print("   (operator changes production db_max_connections while this waits)")
                ok = True if a.auto else input("   allow? [y/N] ").strip().lower() == "y"
                print(f"   human: {'ALLOW' if ok else 'DENY'}\n")
                decisions.append({"type": "user.tool_approval", "thread_id": p.thread_id, "tool_call_id": ref.id,
                                  "approval": {"status": "allow"} if ok else {"status": "deny", "reason": "denied by operator"}})
        with client.sessions.subscribe_to_turn(session_id=sid, turn_id=state["turn"], after_event_id=state["last"],
                                               request_options={"timeout": 600}) as resume:
            client.sessions.create_turn_events(session_id=sid, turn_id=state["turn"], events=decisions)
            pending = read(resume, events, state)

    final = [e for e in events.values() if e.type == "model.message" and getattr(e, "content", None)]
    if final:
        c = final[-1].content
        print("\nagent:", c if isinstance(c, str) else json.dumps(c, default=str)[:1500])
    print(f"\nturn finished: {state['done']}")


if __name__ == "__main__":
    main()
