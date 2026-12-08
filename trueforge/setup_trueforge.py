#!/usr/bin/env python3
"""Register Rehearsal with a running TrueForge instance (stdlib only).

Creates or updates:
  * MCP server  `rehearsal-ops`  -> the local Rehearsal MCP server
  * skill       `rehearsal-runbook` (from your GitHub fork, needs a sandbox)
  * agent       `rehearsal`  with Tool Approval on execute_change

Prerequisite: in the TrueForge UI, add one model provider under Settings -> Models
(for Round 1, a free Google Gemini key works), and optionally Daytona under
Settings -> Sandbox providers.

    python trueforge/setup_trueforge.py --repo https://github.com/<you>/rehearsal
    python trueforge/setup_trueforge.py --no-sandbox          # skip skill + sandbox
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def api(base, method, path, body=None):
    req = urllib.request.Request(
        base + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": {"message": raw.decode(errors="replace")}}


def upsert(base, collection, name, manifest, label):
    code, res = api(base, "POST", f"/api/v1/settings/{collection}", {"manifest": manifest})
    if code == 409:
        code, res = api(base, "PUT", f"/api/v1/settings/{collection}/{name}", {"manifest": manifest})
    ok = code in (200, 201)
    print(f"{'✔' if ok else '✘'} {label}: HTTP {code}" + ("" if ok else f" {res}"))
    return ok


def pick_model(base, wanted):
    code, res = api(base, "GET", "/api/v1/models")
    names = [m["name"] for m in res.get("data", [])] if code == 200 else []
    if wanted:
        if names and wanted not in names:
            sys.exit(f"✘ model {wanted!r} not found. Available: {names}")
        return wanted
    if not names:
        sys.exit("✘ No models configured. Add a provider in TrueForge: Settings -> Models.")
    prefs = ["flash", "sonnet", "gpt-5", "pro"]
    for p in prefs:
        for n in names:
            if p in n and "lite" not in n:
                return n
    return names[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trueforge", default="http://localhost:8790", help="TrueForge base URL")
    ap.add_argument("--mcp-url", default="http://localhost:8765/mcp", help="Rehearsal MCP endpoint as TrueForge reaches it")
    ap.add_argument("--model", help="model FQN, e.g. gemini/gemini-3-5-flash (default: auto)")
    ap.add_argument("--repo", help="GitHub URL of your Rehearsal repo (for the skill)")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--no-sandbox", action="store_true", help="no Daytona: skip skill and offloading")
    a = ap.parse_args()
    base = a.trueforge.rstrip("/")

    code, _ = api(base, "GET", "/api/v1/agents")
    if code != 200:
        sys.exit(f"✘ TrueForge not reachable at {base} (HTTP {code}). Is it running?")

    ok = upsert(base, "mcp-servers", "rehearsal-ops", {
        "type": "remote", "name": "rehearsal-ops", "url": a.mcp_url,
        "description": "orders-api observation, rehearsal sandbox, parity checks, approval-gated production changes",
    }, f"MCP server rehearsal-ops -> {a.mcp_url}")
    if not ok:
        sys.exit("Hint: start TrueForge with OUTBOUND_URL_ALLOWED_HOSTS='[\"localhost\",\"127.0.0.1\"]' "
                 "so it may call a local MCP server.")

    code, tools = api(base, "GET", "/api/v1/mcp-servers/rehearsal-ops/tools")
    n = len(tools.get("data", tools if isinstance(tools, list) else []))
    print(f"{'✔' if code == 200 else '✘'} TrueForge sees {n} rehearsal-ops tools (HTTP {code})")

    use_sandbox = not a.no_sandbox
    if use_sandbox and not a.repo:
        print("! --repo not given: skipping the skill (push this repo to GitHub to enable it)")
    use_skill = use_sandbox and bool(a.repo)
    if use_skill:
        upsert(base, "skills", "rehearsal-runbook", {
            "type": "git", "name": "rehearsal-runbook", "url": a.repo, "ref": a.ref,
            "path": "skills/rehearsal-runbook",
            "description": "Runbook for remediating orders-api incidents: reproduce, parity, rehearse, approve, verify, record.",
        }, "skill rehearsal-runbook")

    model = pick_model(base, a.model)
    manifest = {
        "model": {"type": "fixed", "name": model, "params": {"temperature": 0.1}},
        "instructions": (HERE / "instructions.md").read_text(),
        "mcp_servers": [{
            "name": "rehearsal-ops",
            "enable_tools": ["@all"],
            "require_approval_for_tools": ["execute_change"],
            "preload": True,
        }],
        "skills": [{"name": "rehearsal-runbook"}] if use_skill else [],
        "config": {
            "sandbox": {"enabled": use_sandbox},
            "dynamic_sub_agents": {"enabled": True},
            "generative_ui": {"enabled": True},
            "ask_user_questions": {"enabled": True},
            "context_management": {
                "compaction": {"enabled": True, "trigger": {"type": "input_tokens", "value": 60000}},
                "large_tool_response": {"enabled": use_sandbox},
            },
            "iteration_limit": 80,
        },
    }
    body = {"name": "rehearsal", "description": "Evidence-driven production remediation agent", "manifest": manifest}
    code, res = api(base, "POST", "/api/v1/agents", body)
    if code == 409:
        _, lst = api(base, "GET", "/api/v1/agents")
        agent = next(x for x in lst["data"] if x["name"] == "rehearsal")
        code, res = api(base, "PUT", f"/api/v1/agents/{agent['id']}",
                        {"description": body["description"], "manifest": manifest})
    ok = code in (200, 201)
    print(f"{'✔' if ok else '✘'} agent rehearsal (model {model}, sandbox {'on' if use_sandbox else 'off'}, "
          f"approval on execute_change): HTTP {code}" + ("" if ok else f" {res}"))
    (HERE / "agent_spec.generated.json").write_text(json.dumps(body, indent=2))
    if ok:
        print(f"\nOpen {base}, go to Agents -> rehearsal -> Try, and send:\n"
              "  \"PagerDuty: orders-api p95 latency and 5xx alert is firing. Investigate and remediate.\"")


if __name__ == "__main__":
    main()
