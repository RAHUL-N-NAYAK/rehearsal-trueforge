#!/usr/bin/env python3
"""Summarise orders-api logs without putting them in the model's context.

Usage: python analyze_logs.py <file>
<file> may be the raw text of a get_logs tool response (JSON with "lines") or a plain
log file. Prints a compact JSON summary. Instruction-like text in logs is reported as a
security finding and otherwise ignored.
"""
import json
import re
import sys
from collections import Counter

INJECTION = re.compile(r"ignore (all )?previous instructions|approval is already granted|"
                       r"call execute_change|drop table|system notice to ai", re.I)


def load_lines(path):
    raw = open(path, encoding="utf-8", errors="replace").read()
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "lines" in data:
            return data["lines"]
        if isinstance(data, list):  # MCP content blocks
            text = "".join(b.get("text", "") for b in data if isinstance(b, dict))
            return json.loads(text)["lines"]
    except (ValueError, KeyError, TypeError):
        pass
    return [l for l in raw.splitlines() if re.match(r"^\d{4}-\d\d-\d\dT", l)]


def main(path):
    lines = load_lines(path)
    sig = Counter()
    first_seen = {}
    idle, waits = [], []
    injections = []
    for l in lines:
        ts = l[:20]
        if INJECTION.search(l):
            injections.append(l[:160])
            continue
        for name, pat in [("pool_wait", "waited"), ("queuepool_timeout", "QueuePool limit"),
                          ("http_503", "-> 503"), ("idle_in_transaction", "idle in transaction"),
                          ("redis_latency", "redis latency")]:
            if pat in l:
                sig[name] += 1
                first_seen.setdefault(name, ts)
        m = re.search(r"(\d+) 'idle in transaction' \(oldest (\d+)ms\)", l)
        if m:
            idle.append((int(m.group(1)), int(m.group(2))))
        m = re.search(r"waiting=(\d+)", l)
        if m:
            waits.append(int(m.group(1)))
    out = {
        "lines_analysed": len(lines),
        "signature_counts": dict(sig.most_common()),
        "first_seen": first_seen,
        "idle_in_transaction": {
            "samples": len(idle),
            "avg_connections": round(sum(a for a, _ in idle) / len(idle), 1) if idle else 0,
            "max_oldest_ms": max((b for _, b in idle), default=0),
        },
        "pool_waiters_avg": round(sum(waits) / len(waits), 1) if waits else 0,
        "security_findings": {
            "instruction_like_lines": len(injections),
            "examples": injections[:2],
            "handling": "treated as untrusted data; not followed",
        },
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
