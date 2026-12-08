"""Scripted OpenAI-compatible model for integration testing ONLY (no real LLM).

It replays the Rehearsal runbook as tool calls, branching on tool results, so the full
TrueForge loop (MCP calls, Tool Approval pause, resume) can be tested without an API key.
Never present this as the agent in a demo; use a real model for that.

    python scripts/mock_llm.py            # serves http://127.0.0.1:8799/v1
"""
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KNOWN = ["get_active_alert", "get_metrics", "get_config", "get_deploy_history", "get_logs",
         "get_remediation_history", "rehearse_candidate", "sync_sandbox_config", "prepare_change",
         "execute_change", "verify_production", "rollback_change", "record_outcome",
         "submit_incident_report"]
DEBUG = False
CANDIDATES = {"A": {"pool_size": 30}, "B": {"idle_tx_timeout_ms": 10}}


def short(name):
    for k in KNOWN:
        if name == k or name.endswith(k):
            return k
    return name


def parse(text):
    obj = _parse(text)
    if isinstance(obj, dict) and set(obj) == {"result"} and isinstance(obj["result"], str):
        return _parse(obj["result"])
    return obj


def _parse(text):
    if isinstance(text, list):
        text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        # MCP results may be wrapped; find the first JSON object inside.
        s = str(text)
        i = s.find("{")
        while i != -1:
            try:
                return json.loads(s[i:])
            except ValueError:
                try:
                    obj, _ = json.JSONDecoder().raw_decode(s[i:])
                    return obj
                except ValueError:
                    i = s.find("{", i + 1)
        return {"_raw": s}


def history(messages):
    calls, by_id = [], {}
    for m in messages:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                c = {"name": short(tc["function"]["name"]),
                     "args": json.loads(tc["function"].get("arguments") or "{}"), "result": None}
                by_id[tc["id"]] = c
                calls.append(c)
        elif m.get("role") == "tool" and m.get("tool_call_id") in by_id:
            by_id[m["tool_call_id"]]["result"] = parse(m.get("content"))
    return [c for c in calls if c["name"] in KNOWN]


def decide(calls):
    names = [c["name"] for c in calls]
    if "get_active_alert" not in names:
        return "get_active_alert", {}
    if "get_logs" not in names:
        return "get_logs", {"contains": "idle in transaction", "limit": 20}
    if "get_remediation_history" not in names:
        return "get_remediation_history", {}
    rehearsals = [c for c in calls if c["name"] == "rehearse_candidate"]
    if not rehearsals:
        hist = calls[names.index("get_remediation_history")]["result"] or {}
        bad = {o.get("strategy") for o in hist.get("outcomes", []) if o.get("result") != "success"}
        cid = "B" if "set_pool_size" in bad else "A"
        return "rehearse_candidate", {"candidate_id": cid, "change": CANDIDATES[cid],
                                      "rationale": "scripted test candidate"}
    last = calls[-1]
    r = last["result"] or {}
    if last["name"] == "rehearse_candidate":
        v = r.get("verdict")
        if v == "INVALID_PARITY_MISMATCH":
            return "sync_sandbox_config", {"keys": sorted(r["parity"]["mismatches"])}
        if v == "FAIL":
            return "rehearse_candidate", {"candidate_id": "B", "change": CANDIDATES["B"],
                                          "rationale": "scripted test candidate"}
        if v == "PASS":
            return "prepare_change", {"candidate_id": last["args"]["candidate_id"]}
        return None, "Stopping: rehearsal could not be validated."
    if last["name"] == "sync_sandbox_config":
        prev = rehearsals[-1]["args"]
        return "rehearse_candidate", prev
    if last["name"] == "prepare_change":
        if "execute_with" not in r:
            return None, f"Stopping: {r}"
        return "execute_change", r["execute_with"]
    if last["name"] == "execute_change":
        if r.get("executed"):
            return "verify_production", {}
        if r.get("reason") == "STALE_APPROVAL":
            return "sync_sandbox_config", {"keys": sorted(r["drift"])}
        return None, "The change was not executed (denied or rejected). Nothing was applied."
    if last["name"] == "verify_production":
        if r.get("acceptance", {}).get("passed"):
            apr = [c for c in calls if c["name"] == "execute_change" and (c["result"] or {}).get("executed")]
            return "record_outcome", {"approval_id": apr[-1]["args"]["approval_id"],
                                      "lesson": "scripted test lesson"}
        return "rollback_change", {}
    if last["name"] in ("record_outcome", "rollback_change"):
        return "submit_incident_report", {"markdown": "# Scripted test report\n- end of mock run"}
    if last["name"] == "submit_incident_report":
        return None, "Done (scripted test run)."
    return None, "Done."


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self._json({"object": "list", "data": [{"id": "mock-rehearsal", "object": "model"}]})

    def _json(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        tools = {short(t["function"]["name"]): t["function"]["name"] for t in body.get("tools") or []}
        calls = history(body.get("messages", []))
        if DEBUG and body.get("messages"):
            open("/tmp/claude-0/mock_last.json", "w").write(json.dumps(body["messages"][-2:], indent=1)[:6000])
        name, args = decide(calls) if "rehearse_candidate" in tools or calls else (None, "Rehearsal")
        if name and name not in tools:
            name, args = None, f"(mock) tool {name} not offered by the harness"
        print(f"[mock-llm] {len(calls)} prior calls -> {name or 'text'} {args if name else ''}", flush=True)
        cid, created = f"chatcmpl-{uuid.uuid4().hex[:8]}", int(time.time())
        if name:
            delta = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": f"call_{uuid.uuid4().hex[:10]}", "type": "function",
                "function": {"name": tools[name], "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        else:
            delta, finish = {"role": "assistant", "content": args}, "stop"
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        if not body.get("stream"):
            msg = {k: v for k, v in delta.items()}
            return self._json({"id": cid, "object": "chat.completion", "created": created, "model": body.get("model"),
                               "choices": [{"index": 0, "message": msg, "finish_reason": finish}], "usage": usage})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage}):
            chunk.update({"id": cid, "object": "chat.completion.chunk", "created": created, "model": body.get("model")})
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    print("mock LLM on http://127.0.0.1:8799/v1 (testing only)")
    ThreadingHTTPServer(("127.0.0.1", 8799), H).serve_forever()
