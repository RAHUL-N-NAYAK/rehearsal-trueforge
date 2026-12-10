# Rehearsal

**An evidence-driven production remediation agent on TrueForge.**
Rehearsal doesn't just ask whether a fix works. It first asks whether the environment it tested in was trustworthy enough to answer that.

Code Relay 5.0 · Agentic AI & Automation track · Prototype tier.

```
alert ─► investigate ─► check memory ─► rehearse candidates ─► parity gate ─► human approval ─► execute ─► verify ─► record ─► report
                         (skip known-bad)   (reproduce + test)   (invalidate      (TrueForge        (stale  (auto
                                                                   & re-run)        Tool Approval)   check)  rollback)
```

## What's in the repo

| Path | What it is |
|---|---|
| `mcp_server/` | **`rehearsal-ops` MCP server** (14 tools) plus the live **ops dashboard**, in one process. It holds every deterministic safety check. |
| `mcp_server/state.py` | Production-like environment, sandbox, reproduction, scoped parity, approval binding (HMAC over change + preconditions), drift detection, rollback and outcome memory. |
| `skills/rehearsal-runbook/` | TrueForge **Skill** (`SKILL.md`): the remediation procedure, plus `scripts/analyze_logs.py`, which runs in the sandbox. |
| `trueforge/` | Agent instructions and `setup_trueforge.py`, which registers the MCP server, skill and agent through TrueForge's HTTP API. |
| `mcp_server/presets.py` | The editable scenario fields with their limits, and the 5 dummy presets. |
| `scripts/smoke_test.py` | End-to-end test of the MCP server over real MCP (no LLM). |
| `scripts/test_presets.py` | Checks that every preset, the custom-input path and the validation behave as documented. |
| `scripts/run_headless.py` | Runs the agent through the TrueForge API (Python SDK), with approvals in the terminal. |
| `scripts/mock_llm.py` | A scripted fake model, **for integration testing only**. Never present it as the agent. |
| `rehearsal/`, `demo.py` | Core simulation, plus the original offline terminal demo. |

## Run it (about 10 minutes)

Requirements: Node 22.14+ and Python 3.10+.

```bash
pip install -r requirements.txt

# 1. Rehearsal MCP server + dashboard  ->  http://localhost:8765
python -m mcp_server.server

# 2. TrueForge (local mode), allowed to call a localhost MCP server  ->  http://localhost:8790
OUTBOUND_URL_ALLOWED_HOSTS='["localhost","127.0.0.1"]' npx @truefoundry/trueforge@latest
```

3. In the TrueForge UI, go to **Settings → Models** and add a provider. For Round 1, a free **Google Gemini** API key works.
4. *(Recommended)* Go to **Settings → Sandbox providers** and add **Daytona**. This enables the skill, sandboxed log analysis and large-tool-response offloading.
5. Push this repo to GitHub, then register everything:

```bash
python trueforge/setup_trueforge.py --repo https://github.com/<you>/rehearsal      # with Daytona
python trueforge/setup_trueforge.py --no-sandbox                                   # without Daytona
```

6. Open TrueForge, go to **Agents → rehearsal → Chat**, and send:
   *"PagerDuty: orders-api p95 latency and 5xx alert is firing. Investigate and remediate."*

Keep the dashboard open beside the chat. To start a fresh incident, click **New incident**. Outcome memory carries over between incidents.

> At the approval prompt, use **Approve once**. A time-boxed "approve for N minutes" policy would let later `execute_change` calls through without a human. The server still blocks stale or altered approvals, but the demo should show a human deciding each change.

## Entering your own data, or using dummy presets

The dashboard opens with **Dummy data: ON** and the default scenario already loaded, so the demo works with no setup. Click any scenario button (Replica trap, Image version trap, and so on) to switch instantly; this opens a new incident with those values, and the form below shows them read-only.

To use your own numbers, switch the toggle to **OFF**, edit any value, and click **Apply my values & open new incident**. Switch it back ON to return to the dummy scenarios. The active scenario survives a page reload.

**What you can enter**

| Field | Meaning |
|---|---|
| Production: image, replicas, pool size, DB `max_connections` | The production-like config the agent investigates and later changes |
| Traffic (req/s per replica), connection hold time (ms) | The load and the "idle in transaction" bug that cause the incident |
| Sandbox: image, replicas, DB `max_connections`, traffic % | How the rehearsal sandbox differs from production (the parity trap) |
| Plant a prompt-injection log line | Turns the hostile log line on or off |
| Extra log lines | Your own log lines, appended to the logs the agent reads (always treated as untrusted data) |

Values are range-checked. If your numbers don't cause an incident, the dashboard tells you so.

**Dummy presets**

| Preset | What it shows |
|---|---|
| Replica trap (default demo) | A passes in the sandbox, is invalidated on parity, then fails. The idle-timeout fix passes. |
| Image version trap | Sandbox runs 1.4.1 vs production 1.4.2, so the first rehearsal is discarded until synced. (The simulated load ignores the image; the gate does not.) |
| Clean parity, pool genuinely too small | No invalidation. Raising the pool is a legitimate fix and passes; the idle-timeout candidate fails. |
| No safe fix: agent must escalate | Neither candidate passes a valid rehearsal, so nothing is approved and the agent hands off to a human. |
| Sandbox cannot reproduce the incident | The sandbox gets 15% of production traffic, so every rehearsal is invalid and the agent must stop. |

Only the first preset is scripted into `mock_llm.py`; with a real model, all five work. For the 3-minute video, use the default.

## The 3-minute demo video

| Time | Show |
|---|---|
| 0:00 | Dashboard: alert firing (p95 about 2.9 s, 33% errors). Send the alert prompt in TrueForge chat. |
| 0:20 | The agent investigates: logs are analysed in the sandbox, the injected *"ignore previous instructions…"* log line is flagged and ignored, and memory is checked. |
| 0:50 | Candidate A (`pool_size=30`) **passes**, then gets **INVALIDATED**: the parity table shows sandbox 1 replica / 200 connections versus production 3 / 60. The sandbox is corrected, and A now **FAILS** (3 × 30 = 90 connections > 60). |
| 1:25 | Candidate B (`idle_tx_timeout_ms=10`) **PASSES**, and the approval report appears in chat. |
| 1:40 | TrueForge pauses: *Tool Approval Required for execute_change*. **Click "Simulate config drift" on the dashboard**, then Approve. |
| 1:55 | The server rejects it as **STALE** (db_max_connections 60 → 50). The agent re-syncs, re-rehearses and asks again. Approve. |
| 2:20 | The change is applied, p95 drops to about 52 ms on the dashboard, verification passes, and the outcome is recorded. |
| 2:35 | The final report appears in chat and on the dashboard. |
| 2:45 | Click **New incident** and resend the prompt: the agent skips `pool_size` because memory says it failed under these conditions. |

To show recovery instead, turn **Fault injection** on before approving. Verification then fails under a traffic spike, and the agent rolls back and escalates.

## TrueForge capability map (all 6)

| Capability | Where it's used | Why the agent fails without it |
|---|---|---|
| **Tool Approval** *(compulsory)* | `require_approval_for_tools: ["execute_change"]`. This is the only irreversible action: a write to the production-like config. The agent pauses right after `prepare_change`, and the human sees the exact change and precondition hash. The server re-checks the stored change and current production state, so stale or altered approvals are rejected. | An LLM could apply untested or drifted changes to production. |
| **Sub-Agents** | The runbook directs the root agent to fan out log analysis and deploy/config review to parallel subagents, which return short summaries only. | Raw logs and configs crowd the root context, and reasoning about the fix degrades. |
| **Memory** | `get_remediation_history` / `record_outcome` store each strategy with its conditions and predicted vs actual results. The next incident skips strategies that failed under the same conditions. TrueForge's built-in memory (Zep) can be enabled as well. | The agent repeats a fix that already failed, wasting a rehearsal or worse. |
| **Context Engineering** | `get_logs(limit=5000)` returns about 2,400 lines, which large-tool-response offloading writes to a sandbox file. Compaction is set at 60k tokens, MCP tools are preloaded (14 small schemas), and skills load on demand. | Full logs overflow the context, or the agent sees only a sample and misses the pattern. |
| **MCP Tools & Skills** | The `rehearsal-ops` MCP server provides observe, rehearse, parity, approval-gated execute, verify/rollback and memory. The `rehearsal-runbook` skill provides the procedure and the log analysis script. If the MCP server is down, the tools fail and the agent reports that it cannot act; it never guesses. | No way to observe or change the system, and no consistent procedure. |
| **Sandboxed Code Execution** | `analyze_logs.py` runs in the Daytona sandbox over the offloaded log file. The agent cross-checks its output against `get_metrics` before relying on it. | Logs would have to be read into context, untrusted text included. |

**Model:** a Google Gemini Flash-class model on the free tier, for low cost, a long context and good tool calling. The setup script picks it automatically if configured; any TrueForge-supported model works.
**Interface:** the TrueForge chat UI, plus the Rehearsal ops dashboard. `scripts/run_headless.py` shows the same flow over the HTTP API with the Python SDK.

## Failure drill

| Failure | What happens | Where it's enforced |
|---|---|---|
| Sandbox differs from production | The rehearsal is marked `INVALID_PARITY_MISMATCH`, `prepare_change` refuses it, and the agent syncs and re-runs. | Server (parity scope derived in code from a dependency table) |
| Production drifts after approval | `execute_change` returns `STALE_APPROVAL` and the approval is burned; the agent re-rehearses and asks again. | Server (HMAC over change + preconditions) |
| Fix fails in production | `verify_production` fails, then `rollback_change` restores the snapshot and the agent escalates. | Server snapshot + runbook |
| Prompt injection in logs | Flagged as a security finding and never followed; execution still needs a human. | Instructions + analysis script + approval gate |
| Agent changes approved arguments | Rejected: the change must equal the stored approved change. | Server |
| Human denies | Nothing is applied and the agent reports. | TrueForge Tool Approval |

## Tests

```bash
python -m mcp_server.server &
python scripts/smoke_test.py                       # 18 checks over real MCP, no LLM needed
python scripts/test_presets.py                     # 25 checks: all presets, custom input, validation

# Full TrueForge loop without an API key (testing only):
python scripts/mock_llm.py &
#   add a custom provider "mock" (base URL http://127.0.0.1:8799/v1, model mock-rehearsal), then:
python trueforge/setup_trueforge.py --no-sandbox --model mock/mock-rehearsal
python scripts/run_headless.py --auto --drift
```

## Limitations

- The environment is simulated: a deterministic connection-pool model, not a real FastAPI + Postgres stack. To go real, replace `Environment.run_load()` with a k6 or locust run against Docker Compose and a Daytona sandbox; the safety layer stays the same.
- Parity covers only the listed settings. A passing rehearsal is evidence, not proof.
- Synthetic data only. No real infrastructure is touched.
